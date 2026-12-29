package supervisor

import (
	"bytes"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const testUUID = "0f8fad5b-d9cb-469f-a165-70867728950e"

func decode(t *testing.T, text string) *Obj {
	t.Helper()
	v, err := py.Decode(text)
	if err != nil {
		t.Fatalf("%v in %s", err, text)
	}
	return v.(*Obj)
}

func wantJSON(t *testing.T, got any, want string) {
	t.Helper()
	if text := jsonLine(got); text != want {
		t.Errorf("got  %s\nwant %s", text, want)
	}
}

func wantError(t *testing.T, err error, part string) {
	t.Helper()
	if err == nil || !strings.Contains(err.Error(), part) {
		t.Errorf("error %v, want one with %q", err, part)
	}
}

// fakePrograms makes PATH a directory with only these shell scripts.
func fakePrograms(t *testing.T, scripts map[string]string) string {
	t.Helper()
	dir := t.TempDir()
	for name, script := range scripts {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("#!/bin/sh\n"+script), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", dir)
	return dir
}

func TestParseProjectReportBeforeTheItems(t *testing.T) {
	block := func(body string) string { return "x\n```project-report\r\n" + body + "\n  ```\n" }
	fields := `"project_id": "P-0001", "summary": "s", "reviews": [], "plans": [], "questions": []`
	for _, c := range []struct{ text, want string }{
		{"```project-report\n```", "no project-report block found"},
		{block(`{`), "invalid JSON in project-report block: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"},
		{block(`[]`), "project-report must be a JSON object"},
		{block(`{"status": "idle", "summary": ""}`), "missing fields: ['project_id', 'reviews', 'plans', 'questions']"},
		{block(`{"status": "x'", ` + fields + `}`), `invalid status "x'"`},
		{block(`{"status": "needs_input", ` + fields + `}`), "status needs_input requires at least one question"},
		{block(`{"status": "idle", ` + fields + `, "done": " "}`), "done, when given, must be a non-empty summary string"},
		{block(`{"status": "idle", ` + fields + `}`), "project_id 'P-0001' does not match 'P-0002'"},
	} {
		if got := parseProjectReport(c.text, "P-0002").S("error"); got != c.want {
			t.Errorf("%q: %s, want %s", c.text, got, c.want)
		}
	}
	// The last block counts.
	last := parseProjectReport(block(`{`)+block(`{"status": "idle", `+fields+`}`), nil)
	wantJSON(t, last.V("ok"), "true")
}

func TestPlanActions(t *testing.T) {
	state := decode(t, `{"projects": [{"id": "P-0001", "name": "a|b", "uid": "20260101_000000", "user_actions": [{"proposal": {"title": "Old"}}]}],
		"tasks": [{"id": "T-0001", "project_id": "P-0001", "worker_ids": ["w-0001", "w-0002"], "redos": [{"text": "again"}]}, {"id": "T-0002", "project_id": "P-0002"}],
		"workers": [{"id": "w-0001", "task_id": "T-0001", "observed_state": "idle", "intended_state": "running", "review": {"id": "R-0001", "state": "requested", "message_ref": "m1"}, "last_report": {"message_ref": "m1"}},
			{"id": "w-0002", "task_id": "T-0001", "observed_state": "idle", "intended_state": "running"}],
		"history": [{"id": "T-0009", "project": {"id": "P-0001"}}]}`)
	report := decode(t, `{"status": "needs_input", "done": "all", "reviews": [{"review_id": "R-0001", "verdict": "approve"}, {"review_id": "R-0009", "verdict": "approve"}],
		"plans": [{"kind": "new", "title": "Old", "text": "t"}, {"kind": "new", "title": "New", "text": "t", "done_when": " d "}, {"kind": "redo", "task_id": "T-0001", "text": "again"},
			{"kind": "redo", "task_id": "T-0001", "text": "x"}, {"kind": "redo", "task_id": "T-0001", "text": "y", "worker_id": "w-0002"}, {"kind": "redo", "task_id": "T-0002", "text": "x"}, {"kind": "redo", "task_id": "T-0009", "text": "x"}],
		"questions": ["q", {"task_id": "T-0001", "text": "r"}, {"task_id": "T-0002", "text": "s"}]}`)
	actions, err := planActions(state, "P-0001", report, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	var kinds []string
	for _, a := range objects(actions) {
		kinds = append(kinds, a.S("kind"))
	}
	want := "approve_ok stale_silent proposal_dup proposal_note redo_dup redo_ambiguous redo_send redo_foreign redo_archived question question question project_done"
	if got := strings.Join(kinds, " "); got != want {
		t.Errorf("got  %s\nwant %s", got, want)
	}
	wantJSON(t, actions[3], `{"kind": "proposal_note", "title": "New", "text": "t", "parent": "20260101_000000", "done_when": "d"}`)
	wantJSON(t, actions[11], `{"kind": "question", "uid": "20260101_000000", "text": "T-0002: s"}`)
	// A worker that runs again is not reviewed on its old message.
	actions, _ = planActions(state, "P-0001", report, []any{"w-0001"}, nil)
	wantJSON(t, actions[0].(*Obj).V("kind"), `"stale_notify"`)
	_, err = planActions(state, "P-9", report, nil, nil)
	wantError(t, err, "project P-9 not found")
}

func TestParentProjectID(t *testing.T) {
	state := decode(t, `{"projects": [{"id": "P-0001", "uid": "20260101_000000", "close": {}}, {"id": "P-0002", "note": "a/My note.md"}, {"id": "P-0003", "uid": "u3", "close": {"at": "x"}}]}`)
	for parent, want := range map[string]string{
		`"[[20260101_000000]]"`: `"P-0001"`, `"x/20260101_000000.md"`: `"P-0001"`, `["[[a/My note|T]] [[z]]"]`: `"P-0002"`, `"[[u3]]"`: "null", `""`: "null", `null`: "null", `5`: "null",
	} {
		v, _ := py.Decode(parent)
		if got := jsonLine(parentProjectID(state, v)); got != want {
			t.Errorf("%s: %s, want %s", parent, got, want)
		}
	}
}

func TestManagerReconcile(t *testing.T) {
	now := "2026-01-01T12:00:00+09:00"
	row, events := `{"session_id": "`+testUUID+`", "running": false}`, `{"last_message_ref": "m2"}`
	for _, c := range []struct{ name, manager, rows, events, want string }{
		{"a message", `"last_report": {"message_ref": "m1"}`, row, events, `update idle; handle_turn`},
		{"a handled message", `"last_report": {"message_ref": "m2"}`, row, events, `update idle`},
		{"an approval", ``, row, `{"pending_approval": true}`, `pending_approval; update needs_input`},
		{"gone with a conversation", ``, ``, events, `resume`},
		{"gone after a resume", `"resumed_at": "x"`, ``, events, `replace`},
		{"gone without a message", ``, ``, `{}`, `replace`},
		{"started twice", `"restarts": ["2026-01-01T11:50:00+09:00", "2026-01-01T11:55:00+09:00"]`, ``, events, `restart_wait; update missing`},
		{"started long ago", `"restarts": ["2026-01-01T09:55:00+09:00"]`, ``, events, `resume`},
		{"to be ended", `"intended_state": "terminated"`, row[:len(row)-1] + `, "archived": true}`, events, `update terminated`},
		{"another session", `"previous_session_ids": ["old"]`, `{"session_id": "z", "started_by": "old"}, {"session_id": "old"}, ` + row, `{}`, `foreign_session; stale_previous; update idle`},
	} {
		if c.manager != "" {
			c.manager = ", " + c.manager
		}
		manager := decode(t, `{"session_id": "`+testUUID+`", "runtime": "herdr"`+c.manager+`}`)
		var got []string
		for _, d := range objects(managerReconcile(manager, decode(t, `{"rows": [`+c.rows+`]}`).L("rows"), decode(t, c.events), now, false)) {
			text := d.S("decision")
			if text == "update" {
				text += " " + d.S("observed_state")
			}
			got = append(got, text)
		}
		if strings.Join(got, "; ") != c.want {
			t.Errorf("%s: %q, want %q", c.name, got, c.want)
		}
	}
}

func TestParseTime(t *testing.T) {
	for text, want := range map[string]string{
		"2026-01-01T00:00:00Z": "2026-01-01T00:00:00+00:00", "20260101T0102+0930": "2026-01-01T01:02:00+09:30",
		"2026-01-01 01:02:03.5-09:00:30": "2026-01-01T01:02:03-09:00:30", "2026-01-01T": "", "2026-13-01": "", "2026-01-01T1": "", "２０２６-01-01": "",
	} {
		got := ""
		if v, ok := parseTime(text); ok {
			got = py.ISO(v.Time)
		}
		if got != want {
			t.Errorf("%s: %s, want %s", text, got, want)
		}
	}
	local, ok := parseTime("2026-01-01T00:00:00")
	if !ok || !local.Equal(time.Date(2026, 1, 1, 0, 0, 0, 0, time.Local)) {
		t.Errorf("a time without a zone is local: %v", local)
	}
}

func workerState(t *testing.T, more string) *Obj {
	return decode(t, `{"tasks": [{"id": "T-0001"}], "projects": [], "workers": [{"id": "w-0001", "handle": "w-0001", "task_id": "T-0001", "kind": "git",
		"worktree_path": "/w t", "intended_state": "queued", "title": "T", "runtime": "herdr", "session_id": "`+testUUID+`"`+more+`}]}`)
}

func TestLaunchArgv(t *testing.T) {
	herdr := decode(t, `{"worker_path": "/a:/b"}`)
	argv, err := launchArgv(workerState(t, `, "model": "opus"`), "w-0001", "go\n", herdr, "t9", "/fig", launchBrief{prefix: "x-", doneWhen: "\n go \n"})
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"hc", "run", "--bg", "--json", "--name", "x-w-0001", "--cwd", "/w t", "--label", "sv=worker", "--label", "task=T-0001", "--outlive-parent",
		"--parent", "t9", "--no-notify", "env", "PATH=/a:/b", "claude", "--session-id", testUUID, "--add-dir", "/fig", "--model", "opus",
		"--permission-mode", "auto", "-n", "T", "--allowedTools=Bash(hc send x-sv:*)", "go\n"}
	if !slices.Equal(argv, want) {
		t.Errorf("got  %q\nwant %q", argv, want)
	}
	for _, c := range []struct {
		more, prompt string
		brief        launchBrief
		want         string
	}{
		{`, "worktree_path": "w"`, "go", launchBrief{}, "w-0001 has no absolute worktree_path (run prepare-worktree first)"},
		{`, "session_id": "x"`, "go", launchBrief{}, "has no uuid session_id"},
		{`, "runtime": "cloud"`, "go", launchBrief{}, "must have runtime 'herdr'"},
		{``, " \n", launchBrief{}, "the prompt is empty"},
		{``, "go", launchBrief{doneWhen: "- a\n- go"}, "Done when:"},
		{``, "go", launchBrief{related: py.Obj("関連資料", "- b")}, "lacks these lines of `## 関連資料`"},
	} {
		_, err := launchArgv(workerState(t, c.more), "w-0001", c.prompt, py.NewObject(), nil, "", c.brief)
		wantError(t, err, c.want)
	}
	_, err = launchArgv(workerState(t, ""), "w-0002", "go", herdr, nil, "", launchBrief{})
	wantError(t, err, "w-0002 is neither a worker id nor a manager handle")
	// The other running workers count, the one to start does not.
	state := workerState(t, `, "intended_state": "running"`)
	other := state.L("workers")[0].(*Obj).Copy("id", "w-0002")
	state.Set("workers", append(state.L("workers"), other))
	_, err = launchArgv(state, "w-0001", "go", decode(t, `{"max_workers": 1}`), nil, "", launchBrief{})
	wantError(t, err, "max_workers 1 reached (w-0002); start w-0001 after one finishes")
}

func TestSendArgv(t *testing.T) {
	argv, err := sendArgv(workerState(t, ""), "w-0001", "-x\n\n", "p-")
	if err != nil || !slices.Equal(argv, []string{"hc", "send", "p-w-0001", "--", "-x"}) {
		t.Errorf("%q %v", argv, err)
	}
	argv, err = sendArgv(workerState(t, `, "runtime": "cloud", "session_id": "session_1"`), "w-0001", "x", "p-")
	if err != nil || !slices.Equal(argv, []string{"claude", "-p", "--cloud", "session_1", "--output-format", "json"}) {
		t.Errorf("%q %v", argv, err)
	}
}

func TestCheckReviewRequest(t *testing.T) {
	check := func(message string) error {
		return checkReviewRequest(message, func(id string) (any, error) { return "- done of " + id, nil })
	}
	head := "\nFrom the supervisor: Review request R-0001 for worker w-0001"
	wantError(t, check(head+"\n- other"), "the Review request R-0001 lacks these lines")
	for _, passes := range []string{"hello", head + "\n- done of w-0001", head + "x", head + "９a"} {
		if err := check(passes); err != nil {
			t.Errorf("%q: %v", passes, err)
		}
	}
}

func TestRunInPTY(t *testing.T) {
	dir := t.TempDir()
	run := func(cwd string, timeout time.Duration, argv ...string) (int, string) {
		t.Helper()
		code, output, err := runInPTY(argv, cwd, timeout)
		if err != nil {
			t.Fatal(err)
		}
		return code, output
	}
	if code, out := run(dir, time.Minute, "/bin/sh", "-c", "test -t 0 && test -t 1 && echo tty; exit 3"); code != 3 || out != "tty\r\n" {
		t.Errorf("%d %q", code, out)
	}
	if code, out := run(dir+"/none", time.Minute, "/bin/sh"); code != 127 || !strings.Contains(out, "No such file or directory: '"+dir+"/none'\r\n") {
		t.Errorf("%d %q", code, out)
	}
	if code, out := run(dir, time.Minute, "no-such-program-x"); code != 127 || !strings.HasSuffix(out, ": [Errno 2] No such file or directory\r\n") {
		t.Errorf("%d %q", code, out)
	}
	if code, _ := run(dir, 100*time.Millisecond, "/bin/sleep", "30"); code >= 0 {
		t.Errorf("a program that does not end is stopped by a signal, not %d", code)
	}
	created := parseCloudCreated("\x1b[1mView: \x1b]8;;x\x07https://claude.ai/code/session_a1\x1b]8;;\x1b\\\r\n")
	wantJSON(t, created, `{"session_id": "session_a1", "url": "https://claude.ai/code/session_a1"}`)
}

func TestDecodeReplacing(t *testing.T) {
	for text, want := range map[string]string{
		"aé": "aé", "a\xe3\x81": "a\uFFFD", "\xe3\x81x": "\uFFFDx", "\xf0\x9f\x98": "\uFFFD", "\xff\xff": "\uFFFD\uFFFD", "\xed\xa0\x80": "\uFFFD\uFFFD\uFFFD",
	} {
		if got := decodeReplacing([]byte(text)); got != want {
			t.Errorf("%q: %q, want %q", text, got, want)
		}
	}
}

func assistant(ref, id, text string) string {
	return `{"type": "assistant", "uuid": "` + ref + `", "message": {"id": "` + id + `", "content": [{"type": "text", "text": "` + text + `"}]}}` + "\n"
}

func TestLastMessage(t *testing.T) {
	lines := strings.Split(assistant("a", "m1", "x")+assistant("b", "m2", "1")+"{\n"+assistant("c", "m2", "2")+assistant("d", "m3", ""), "\n")
	wantJSON(t, lastAssistantMessage(lines), `{"message_ref": "c", "text": "1\n2"}`)
	if lastAssistantMessage(nil) != nil {
		t.Error("no message")
	}
	config := t.TempDir()
	t.Setenv("CLAUDE_CONFIG_DIR", config+"//.")
	if _, err := transcriptPath("/a", "s"); err == nil || !strings.Contains(err.Error(), "under "+config+"/projects;") {
		t.Errorf("%v", err)
	}
	moved, direct := config+"/projects/other/s.jsonl", config+"/projects/-a-b-e--/s.jsonl"
	for _, path := range []string{moved, direct} {
		os.MkdirAll(filepath.Dir(path), 0o755)
		// The message is far before the end, so the whole file is read.
		os.WriteFile(path, []byte(assistant("z", "m", "x")+strings.Repeat("y", 1_000_100)), 0o644)
		if got, err := transcriptPath("/a.b/é", "s"); err != nil || got != path {
			t.Errorf("%s %v, want %s", got, err, path)
		}
	}
	if ref, err := latestRef(direct); err != nil || ref != "z" {
		t.Errorf("%v %v", ref, err)
	}
}

func TestAttentionMessage(t *testing.T) {
	seen, standing := map[string]attentionDue{}, py.Obj("a", "A", "b", "B", "c", "A")
	for _, c := range []struct {
		now  float64
		want any
	}{{0, nil}, {299, nil}, {300, "attention: A, B"}, {301, nil}, {3900, "attention: A, B"}, {11099, nil}, {11100, "attention: A, B"}} {
		if got := attentionMessage(standing, seen, c.now, 300); got != c.want {
			t.Errorf("%v: %v, want %v", c.now, got, c.want)
		}
	}
	if attentionMessage(py.NewObject(), seen, 0, 300); len(seen) != 0 {
		t.Error("what is over is forgotten")
	}
}

func TestTurnStart(t *testing.T) {
	state := workerState(t, `, "intended_state": "running", "observed_state": "idle", "last_report": {"message_ref": "m1"}`)
	state.L("workers")[0].(*Obj).Set("intended_state", "running")
	nothing := decode(t, `{"events": [], "warnings": []}`)
	start := func(terminals string, ref any) *Obj {
		read := func(string) any { return ref }
		return turnStart(state, nothing, []any{[]any{}, []any{}}, decode(t, `{"t": [`+terminals+`]}`).L("t"), read, "2026-01-01T00:00:00Z", "", nil)
	}
	watch, worker := `{"name": "sv-watch", "state": "live"}`, `{"name": "w-0001", "state": "live", "status": "done"}, `
	wantJSON(t, start(worker+watch, "m1"), `{}`)
	wantJSON(t, start(worker+watch, "m2").L("sessions")[0].(*Obj).V("new_message"), `"m2"`)
	found := start("", "m1")
	wantJSON(t, found.V("warnings"), `["sv-watch is not running"]`)
	wantJSON(t, attention(found, state, 8), `{"w-0001 missing None": "w-0001 missing"}`)
	if out := turnStart(state, nothing, []any{[]any{}, []any{}}, nil, nil, "2026-01-01T00:00:00Z", "", nil); out.Len() != 0 {
		t.Errorf("sessions that could not be read are not missing: %s", jsonLine(out))
	}
}

func TestLaunchPlanStartsAndReplacesItself(t *testing.T) {
	dir := t.TempDir()
	fakePrograms(t, map[string]string{"hc": `echo "$1 $#" > "` + dir + `/ran"; exit 5`})
	state := `{"schema_version": 3, "tasks": [], "workers": [], "projects": [{"id": "P-0001", "dir": "` + dir + `", "manager": {"runtime": "herdr", "session_id": "` + testUUID + `", "handle": "p-0001"}}]}`
	os.WriteFile(dir+"/state.json", []byte(state), 0o644)
	values := args.Values{"state": dir + "/state.json", "claude-md": dir + "/CLAUDE.md", "worker": "p-0001", "resume": true, "run": true}
	if code, err := cmdLaunchPlan(values); code != 5 || err != nil {
		t.Fatalf("%d %v", code, err)
	}
	if ran, _ := os.ReadFile(dir + "/ran"); !strings.HasPrefix(string(ran), "run ") {
		t.Errorf("%q", ran)
	}
	var gotDir string
	var gotArgv []string
	saved := execProgram
	defer func() { execProgram = saved }()
	execProgram = func(dir string, argv []string) error { gotDir, gotArgv = dir, argv; return nil }
	delete(values, "run")
	values["exec"] = true
	if _, err := cmdLaunchPlan(values); err != nil {
		t.Fatal(err)
	}
	if gotDir != dir || !slices.Equal(gotArgv[:3], []string{"claude", "--resume", testUUID}) {
		t.Errorf("%s %q", gotDir, gotArgv)
	}
	// The errors of a program that cannot be started.
	if err := saved(dir+"/none", gotArgv); errorText(err) != "[Errno 2] No such file or directory: '"+dir+"/none'" {
		t.Error(errorText(err))
	}
}

func TestRunSendShowsTheErrorWithoutOutput(t *testing.T) {
	var out bytes.Buffer
	savedOut, savedRun := Stdout, Run
	defer func() { Stdout, Run = savedOut, savedRun }()
	Stdout = &out
	Run = func(c Command) (Result, error) { return Result{4, "", " no " + *c.Input}, nil }
	if code, err := runSend([]string{"hc"}, "m\n"); code != 4 || err != nil || out.String() != "no m\n" {
		t.Errorf("%d %v %q", code, err, out.String())
	}
}
