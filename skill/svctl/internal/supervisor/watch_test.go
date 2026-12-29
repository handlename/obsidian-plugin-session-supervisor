package supervisor

import (
	"bytes"
	"errors"
	"strings"
	"testing"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const prURL = "https://github.com/org/repo/pull/42"

func captureWarnings(t *testing.T) *bytes.Buffer {
	var out bytes.Buffer
	saved := Stderr
	Stderr = &out
	t.Cleanup(func() { Stderr = saved })
	return &out
}

func TestWatchMessages(t *testing.T) {
	memo := newWatchMemo()
	scan := decode(t, `{"events": [{"uid": "u2", "event": "e"}, {"uid": "u1", "event": "e"}]}`)
	terminals := decode(t, `{"t": [{"name": "w-0001", "address": "t1", "status": "blocked", "parent": "t9"}, {"name": "w-0002", "address": "t2", "state": "finished", "parent": "sv"},
		{"name": "other", "status": "blocked"}]}`).L("t")
	if got := strings.Join(watchMessages(scan, terminals, "sv", memo), "|"); got != "notes: u1 u2|worker: w-0001 blocked (hc read t1)" {
		t.Error(got)
	}
	if got := watchMessages(scan, terminals, "sv", memo); len(got) != 0 {
		t.Errorf("sent twice: %q", got)
	}
	// Blocked again after it worked.
	watchMessages(scan, []any{terminals[0].(*Obj).Copy("status", "working")}, "sv", memo)
	if got := watchMessages(scan, terminals, "sv", memo); len(got) != 1 {
		t.Errorf("%q", got)
	}
}

const prNode = `{"state": "OPEN", "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": false},
	"nodes": [{"__typename": "StatusContext", "state": "ERROR", "createdAt": "c"}]}}}}]},
	"comments": {"nodes": [{"fullDatabaseId": "9", "publishedAt": "2026-01-02", "body": "b", "author": null}]},
	"reviews": {"nodes": [{"fullDatabaseId": "7", "submittedAt": "2026-01-01", "body": "", "author": {"login": "rev", "__typename": "User"}, "comments": {"nodes": [{"fullDatabaseId": "8", "body": "i"}]}},
		{"fullDatabaseId": "1", "submittedAt": null}]}}`

func TestFetchPRs(t *testing.T) {
	warnings := captureWarnings(t)
	urls := []string{prURL, prURL + "1/", prURL + "2", prURL}
	answer := `{"data": {"viewer": {"login": "me"}, "p0": ` + prNode + `, "p1": null, "p2": {"commits": {"nodes": []}, "comments": null}}}`
	calls := 0
	prs, err := fetchPRs(func(argv ...string) (Result, error) {
		calls++
		if !strings.Contains(argv[6], "p1: resource(url: \""+prURL+"1\") { ...pr }") {
			t.Errorf("%q", argv)
		}
		return Result{1, answer, "some error\n"}, nil
	}, urls)
	if err != nil || calls != 1 || prs.Len() != 1 {
		t.Fatalf("%v %d %v", err, calls, prs.Keys())
	}
	pr := prs.O(prURL)
	wantJSON(t, pr.V("viewer"), `"me"`)
	wantJSON(t, pr.V("statusCheckRollup"), `[{"__typename": "StatusContext", "state": "ERROR", "createdAt": "c", "startedAt": "c"}]`)
	var ids []string
	for _, c := range objects(pr.L("comments")) {
		ids = append(ids, c.S("kind")+":"+py.Str(c.V("id")))
	}
	if got := strings.Join(ids, " "); got != "inline:8 review:7 issue:9" {
		t.Error(got)
	}
	want := "warning: " + prURL + "1/: some error\nwarning: " + prURL + "2: unreadable answer: TypeError(\"'NoneType' object is not subscriptable\")\n"
	if warnings.String() != want {
		t.Errorf("got  %s\nwant %s", warnings, want)
	}
	_, err = fetchPRs(func(...string) (Result, error) { return Result{}, ErrTimeout }, urls)
	if !errors.Is(err, ErrTimeout) {
		t.Errorf("a timeout ends the poll: %v", err)
	}
}

func TestPRCommentMessage(t *testing.T) {
	comments := decode(t, `{"c": [{"kind": "issue", "id": 1, "at": "1", "body": "x", "user": {"login": "me"}}, {"kind": "issue", "id": 2, "at": "2", "body": "x", "user": {"login": "rev"}},
		{"kind": "inline", "id": 3, "at": "3", "body": " `+workerMark+` x", "user": {"login": "me"}}, {"kind": "issue", "id": 4, "at": "4", "body": "x", "user": {"login": "out"}},
		{"kind": "issue", "id": 5, "at": "5", "body": "x", "user": {"login": "ci[bot]"}}]}`).L("c")
	canWrite := func(name string) (bool, error) { return name == "rev", nil }
	for _, c := range []struct{ seen, message, next any }{
		{nil, "pr-comments: T-0001 u own=issue:1 others=issue:2 seen=5", "5"},
		{"1", "pr-comments: T-0001 u own=- others=issue:2 seen=5", "5"},
		{"2", nil, "5"},
		{"5", nil, "5"},
	} {
		message, next, err := prCommentMessage("T-0001", "u", comments, c.seen, "me", canWrite)
		if err != nil || message != c.message || next != c.next {
			t.Errorf("seen %v: %v %v %v", c.seen, message, next, err)
		}
	}
	_, _, err := prCommentMessage("T-0001", "u", comments, py.NewObject(), "me", canWrite)
	wantError(t, err, "a form removed after version 0.3.0")
}

func TestCanWritePR(t *testing.T) {
	for _, c := range []struct {
		done Result
		want bool
		bad  string
	}{
		{Result{0, "write\n", ""}, true, ""}, {Result{0, "read\n", ""}, false, ""}, {Result{1, "", "HTTP 404"}, false, ""}, {Result{1, "", "HTTP 403"}, false, ""},
		{Result{1, "", "HTTP 403: API Rate Limit exceeded"}, false, "gh api repos/org/repo/collaborators/a/permission: HTTP 403"}, {Result{1, "", "no network"}, false, "no network"},
	} {
		perms, calls := map[[2]string]string{}, 0
		run := func(...string) (Result, error) { calls++; return c.done, nil }
		ok, err := canWritePR(run, prURL, "a", perms)
		if c.bad != "" {
			wantError(t, err, c.bad)
			continue
		}
		again, _ := canWritePR(run, prURL, "a", perms)
		if ok != c.want || again != ok || err != nil || calls != 1 {
			t.Errorf("%v: %v %v %v %d", c.done, ok, again, err, calls)
		}
	}
}

func TestPRProblemMessages(t *testing.T) {
	failed := `{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE", "completedAt": "2"}`
	for _, c := range []struct{ record, checks, want string }{
		{`null`, failed, `"pr-ci: T-0001 u failed head=h at=2 tries=0 rerun=no"`},
		{`{"head": "g", "at": "1", "tries": 1}`, failed, `"pr-ci: T-0001 u failed head=h at=2 tries=2 rerun=no"`},
		{`{"head": "h", "at": "1", "tries": 1}`, failed, `"pr-ci: T-0001 u failed head=h at=2 tries=1 rerun=yes"`},
		{`{"head": "h", "at": "2", "tries": 1}`, failed, `null`},
		{`null`, failed + `, {"__typename": "CheckRun", "status": "QUEUED"}`, `null`},
		{`null`, `{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}`, `null`},
		{`{"head": "h", "at": "2", "tries": 1}`, `{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}`, `"pr-ci: T-0001 u passed"`},
	} {
		task := decode(t, `{"id": "T-0001", "pr_ci": {"u": `+c.record+`}, "pr_conflict": {"u": {"head": "h", "base": "main"}}}`)
		pr := decode(t, `{"state": "OPEN", "headRefOid": "h", "baseRefName": "main", "statusCheckRollup": [`+c.checks+`]}`)
		wantJSON(t, prCIMessage(task, "u", pr), c.want)
		wantJSON(t, prConflictMessage(task, "u", pr), `null`)
		wantJSON(t, prConflictMessage(task, "u", pr.Copy("headRefOid", "i")), `"pr-conflict: T-0001 u head=i base=main"`)
	}
}

func TestPRStatusMessage(t *testing.T) {
	status := decode(t, `{"state": "open", "review": "none", "ci": "success", "ready": true}`)
	text := prStatusMessage("T-0001", prURL, status, "A title=b")
	if text != "pr-status: T-0001 "+prURL+" state=open review=none ci=success ready=yes title=A title=b" {
		t.Error(text)
	}
	_, _, _, _, err := parsePRStatusMessage("pr-status: T-0001 u state=open")
	wantError(t, err, "not a pr-status message: 'pr-status: T-0001 u state=open'")
	id, url, back, title, err := parsePRStatusMessage(text + "\n")
	if err != nil || id != "T-0001" || url != prURL || !py.Equal(back, status) || title != "A title=b" {
		t.Errorf("%s %s %v %v %v", id, url, back, title, err)
	}
}

func TestRenameTabs(t *testing.T) {
	state := decode(t, `{"workers": [{"runtime": "herdr", "handle": "w-0001", "title": "修正"}], "projects": []}`)
	spaces := `{"spaces": [{"tabs": [{"id": "a", "name": "x-w-0001", "terminals": [{"name": "x-w-0001"}]}, {"id": "b", "name": "x-w-0001", "terminals": []}, {"id": "c", "name": null}]}]}`
	var calls []string
	run := func(argv ...string) (Result, error) {
		calls = append(calls, strings.Join(argv, " "))
		return Result{0, spaces, ""}, nil
	}
	renames, err := renameTabs(state, run, "x-")
	wantJSON(t, renames, `[["a", "x-w-0001 修正"]]`)
	if err != nil || calls[1] != `herdr-app do tab.rename {"id": "a", "name": "x-w-0001 修正"}` {
		t.Errorf("%v %q", err, calls)
	}
	renames, err = renameTabs(state, func(...string) (Result, error) { return Result{1, "", "no window"}, nil }, "")
	if err != nil || len(renames) != 0 {
		t.Errorf("%v %v", renames, err)
	}
}

func TestWatchOutlivesAnError(t *testing.T) {
	warnings := captureWarnings(t)
	code, err := cmdWatchVault(args.Values{"state": t.TempDir() + "/state.json", "once": true})
	if code != 0 || err != nil || !strings.HasPrefix(warnings.String(), "warning: FileNotFoundError: [Errno 2] No such file or directory: ") {
		t.Errorf("%d %v %s", code, err, warnings)
	}
	for want, err := range map[string]error{
		"KeyError: 'x'": catching(func() error { py.NewObject().At("x"); return nil }),
		"TimeoutExpired: Command '['hc', 'ls']' timed out after 120 seconds": &timeoutError{[]string{"hc", "ls"}},
		"StateError: a; b": failLines([]string{"a", "b"}),
	} {
		if got := exceptionText(err); got != want {
			t.Errorf("%s, want %s", got, want)
		}
	}
}
