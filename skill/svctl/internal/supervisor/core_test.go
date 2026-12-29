package supervisor

import (
	"errors"
	"slices"
	"strings"
	"testing"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const testNow = "2026-10-17T11:00:00+09:00"

// testState has a git worker of a task that is asked to commit.
func testState(t *testing.T) *Obj {
	return decode(t, `{"schema_version": 3, "rev": 4, "updated_at": null,
		"supervisor": {"session_ids": ["s"], "termination_consent": {"text": "ok"}, "last_project_number": 1, "last_action_number": 7},
		"tasks": [{"id": "T-0001", "title": "t", "request": "fix it. you may push", "user_actions": [], "artifacts": [], "worker_ids": ["w-0001"]}],
		"workers": [{"id": "w-0001", "task_id": "T-0001", "session_id": "x", "cwd": "/nowhere/a", "kind": "git", "delivery": "commit",
			"branch": "b", "intended_state": "running", "observed_state": "idle", "last_report": null}],
		"history": [],
		"projects": [{"id": "P-0001", "name": "p", "dir": "/nowhere/p", "context_doc_url": "https://x/", "created_at": "n", "last_review_number": 2,
			"user_actions": [], "manager": {"title": "m", "intended_state": "running", "observed_state": "idle"}}]}`)
}

func row(state *Obj, key string) *Obj { return state.L(key)[0].(*Obj) }

func TestValidate(t *testing.T) {
	if errs := validate(testState(t), relief{}); len(errs) > 0 {
		t.Fatal(errs)
	}
	for name, c := range map[string]struct {
		change func(state, task, worker, project *Obj)
		want   []string
	}{
		"top level": {func(s, _, _, _ *Obj) { s.Set("rev", -1); s.Set("tasks", nil) },
			[]string{"rev must be a non-negative integer", "tasks must be a list"}},
		"shape errors hide the rest": {func(_, task, w, _ *Obj) { task.Set("worker_ids", "w-0001"); w.Set("kind", "x") },
			[]string{"task T-0001: worker_ids must be a list of strings"}},
		"order of the errors": {func(_, task, w, p *Obj) {
			task.Set("status", "odd")
			w.Set("kind", "x")
			w.Set("cwd", "rel")
			p.Set("close", py.Obj("at", "a", "reason", "r"))
		}, []string{"task T-0001: invalid status 'odd'", "worker w-0001: invalid kind 'x'", "worker w-0001: cwd must be an absolute path",
			"project P-0001: a closed project's manager must be intended terminated"}},
		"termination without a branch": {func(_, _, w, _ *Obj) { w.Set("intended_state", "terminated") },
			[]string{"worker w-0001: termination requested but task lacks commit artifacts"}},
		"consent": {func(_, task, _, _ *Obj) {
			task.Set("push_consent", py.Obj("text", "x", "action", "UA-0001", "message", "x"))
		},
			[]string{"task T-0001: push_consent.action must be an AA-NNNN id, with message"}},
		"an id with a last newline": {func(_, task, _, _ *Obj) { task.Set("after", "T-0001\n") }, nil},
		"cycle":                     {func(_, task, _, _ *Obj) { task.Set("after", "T-0001") }, []string{"task T-0001: after must be the T-id of another task"}},
		"runtime": {func(_, _, w, _ *Obj) { w.Set("runtime", "herdr"); w.Set("handle", "h") },
			[]string{"worker w-0001: a herdr session_id must be a lowercase uuid or null, got 'x'",
				"worker w-0001: a herdr handle must be 'w-0001', got 'h'"}},
		"kept without a report": {func(_, task, _, _ *Obj) { task.Set("kept", []any{"w-0001"}) },
			[]string{"task T-0001: kept w-0001 needs a live worker of the task whose latest report is a " +
				"recorded done (artifacts or no_result; an approved or waived review on a project task), once"}},
		"numbers": {func(s, _, _, _ *Obj) { s.O("supervisor").Set("last_project_number", 0) },
			[]string{"project P-0001: number exceeds supervisor.last_project_number 0"}},
	} {
		t.Run(name, func(t *testing.T) {
			state := testState(t)
			c.change(state, row(state, "tasks"), row(state, "workers"), row(state, "projects"))
			if got := validate(state, relief{}); !slices.Equal(got, c.want) {
				t.Errorf("got %q", got)
			}
		})
	}
}

func TestValidateArtifact(t *testing.T) {
	cwds := []any{"/nowhere/a"}
	for _, c := range []struct {
		artifact *Obj
		cwds     []any
		want     string
	}{
		{py.Obj("kind", "file", "path", "/nowhere/a/x"), cwds, ""},
		{py.Obj("kind", "file", "path", "/nowhere/ab"), cwds, "p: file path is outside the worker cwd"},
		{py.Obj("kind", "file", "path", "/nowhere/ab"), []any{}, "p: file path is outside the worker cwd"},
		{py.Obj("kind", "file", "path", "/nowhere/ab"), nil, ""},
		{py.Obj("kind", "pr", "url", "HTTPS://x"), nil, ""},
		{py.Obj("kind", "explainer", "path", "a/b.HTML"), nil, ""},
		{py.Obj("kind", "explainer", "path", "../b.md"), nil, "p: explainer requires the vault-relative path of an explainer page (.html, .md)"},
		{py.Obj("kind", nil), nil, "p: unknown kind None"},
	} {
		if got := strings.Join(validateArtifact("p", c.artifact, c.cwds), "|"); got != c.want {
			t.Errorf("%s: %q", py.ReprV(c.artifact), got)
		}
	}
}

func TestDeriveStatus(t *testing.T) {
	for _, c := range []struct{ task, worker, want string }{
		{`{}`, `{"intended_state": "running", "observed_state": "idle"}`, "running"},
		{`{}`, `{"intended_state": "queued", "observed_state": "none"}`, "waiting"},
		{`{}`, `{"intended_state": "running", "observed_state": "terminated"}`, "needs_user"},
		{`{}`, `{"intended_state": "terminated", "observed_state": "terminated"}`, "done"},
		{`{}`, `{"intended_state": "terminated", "observed_state": "missing"}`, "needs_user"},
		{`{"findings": [{"worker_id": "w"}]}`, `{"intended_state": "terminated", "observed_state": "missing"}`, "done"},
		{`{"kept": ["w"]}`, `{"intended_state": "running", "observed_state": "idle"}`, "done"},
		{`{"kept": ["w"], "subtasks": [{"done": false}]}`, `{"intended_state": "running", "observed_state": "idle"}`, "needs_user"},
		{`{"user_actions": [{"detector": "pr_closed"}]}`, `{"intended_state": "running", "observed_state": "idle"}`, "running"},
		{`{"user_actions": [{}]}`, `{"intended_state": "running", "observed_state": "idle"}`, "needs_user"},
		{`{"cancel": {"at": "a"}}`, `{"intended_state": "running", "observed_state": "idle"}`, "running"},
		{`{"cancel": {"at": "a"}}`, `{"intended_state": "queued", "observed_state": "none"}`, "done"},
	} {
		task, worker := decode(t, c.task), decode(t, c.worker)
		task.Set("worker_ids", []any{"w", "gone"})
		worker.Set("id", "w")
		if got := deriveStatus(task, py.Obj("w", worker)); got != c.want {
			t.Errorf("%s %s: %s", c.task, c.worker, got)
		}
	}
}

func TestSerialStatus(t *testing.T) {
	state := decode(t, `{"tasks": [{"id": "T-3", "after": "T-2"}, {"id": "T-2", "after": "T-1", "cancel": {"at": "a"}}],
		"history": [{"id": "T-1", "branches": [{"ref": "/nowhere/a#one"}, {"ref": "/nowhere/a#two"}, {"ref": "/nowhere/b#three"}]}]}`)
	got, err := serialStatus(state, "T-3", "/nowhere/a")
	if want := `{"task": "T-3", "ready": true, "waiting_for": null, "base": "two"}`; err != nil || jsonLine(got) != want {
		t.Errorf("%s %v", jsonLine(got), err)
	}
	state.L("tasks")[1].(*Obj).Del("cancel")
	if got, _ = serialStatus(state, "T-3", nil); jsonLine(got) != `{"task": "T-3", "ready": false, "waiting_for": "T-2", "base": null}` {
		t.Error(jsonLine(got))
	}
	if _, err = serialStatus(state, "T-9", nil); err == nil || err.Error() != "no live task T-9" {
		t.Error(err)
	}
}

func TestFoldLegacyBranches(t *testing.T) {
	item := decode(t, `{"branches": [{"ref": "/a#new", "head": "1"}]}`)
	rows := decode(t, `{"rows": [{"kind": "branch", "ref": "/a#old"}, {"kind": "commit", "ref": "c1", "url": "https://x/commit/c1"},
		{"kind": "branch", "ref": "/a#new"}, {"kind": "commit", "ref": "c2"}, {"kind": "pr", "url": "https://x"}]}`)
	foldLegacyBranches(item, rows.L("rows"))
	want := `{"branches": [{"ref": "/a#old", "head": "c1", "pushed": true}, {"ref": "/a#new", "head": "1"}], "artifacts": [{"kind": "pr", "url": "https://x"}]}`
	if got := jsonLine(item); got != want {
		t.Error(got)
	}
	item = py.NewObject()
	foldLegacyBranches(item, nil)
	if got := jsonLine(item); got != `{"artifacts": []}` {
		t.Error(got)
	}
}

func refusal(t *testing.T, current, candidate *Obj) string {
	t.Helper()
	_, err := nextState(current, candidate, testNow)
	var state *StateError
	if !errors.As(err, &state) {
		t.Fatalf("not refused: %v", err)
	}
	return strings.Join(state.Errors, "|")
}

func TestNextState(t *testing.T) {
	current := testState(t)
	candidate := testState(t)
	row(candidate, "tasks").Set("branches", []any{py.Obj("ref", "/nowhere/a#b", "head", "c1", "pushed", true)})
	row(candidate, "workers").Set("intended_state", "terminated")
	row(candidate, "workers").Set("observed_state", "terminated")
	asked, err := nextState(current, candidate, testNow)
	if err != nil {
		t.Fatal(err)
	}
	task := row(asked, "tasks")
	if got := jsonLine(task.L("user_actions")); task.S("status") != "needs_user" || !strings.HasPrefix(got, `[{"id": "UA-0008", "description": "The work is done`) {
		t.Errorf("%s %s", task.S("status"), got)
	}
	if row(candidate, "tasks").Has("status") || jsonLine(asked.V("rev")) != "5" {
		t.Error("the candidate changed, or the rev is wrong")
	}

	confirmed := py.DeepCopy(asked).(*Obj)
	row(confirmed, "tasks").Set("confirmed", py.Obj("at", testNow))
	row(confirmed, "tasks").Set("uid", nil)
	done, err := nextState(asked, confirmed, testNow)
	if err != nil {
		t.Fatal(err)
	}
	want := `[{"id": "T-0001", "title": "t", "request": "fix it. you may push", "artifacts": [], "archived_at": "` + testNow +
		`", "branches": [{"ref": "/nowhere/a#b", "head": "c1", "pushed": true}]}]`
	if got := jsonLine(done.V("history")); got != want || len(done.L("tasks")) > 0 || len(done.L("workers")) > 0 {
		t.Error(got)
	}
}

func TestNextStateRefuses(t *testing.T) {
	for name, c := range map[string]struct {
		change func(state, task, worker *Obj)
		want   string
	}{
		"rev": {func(s, _, _ *Obj) { s.Set("rev", "4") }, "candidate rev '4' does not match current rev 4"},
		"removed": {func(s, _, _ *Obj) { s.Set("tasks", []any{}); s.Set("workers", []any{}) },
			"task T-0001 was removed; tasks leave only by being archived by commit|worker w-0001 has a session_id and was removed"},
		"push decision": {func(s, task, w *Obj) {
			s.O("supervisor").Set("termination_consent", nil)
			task.Set("branches", []any{py.Obj("ref", "/nowhere/a#b", "head", "c1")})
			w.Set("intended_state", "terminated")
		}, "worker w-0001: termination requested without supervisor.termination_consent|" +
			"worker w-0001: commit delivery termination requires a push-decision user_action"},
		"consent quote": {func(_, task, w *Obj) {
			w.Set("delivery", "push_pr")
			task.Set("push_consent", py.Obj("text", "do push"))
		}, "worker w-0001" + consentQuote},
		"consent message": {func(_, task, _ *Obj) { task.Set("push_consent", py.Obj("text", "go", "message", "go")) },
			"task T-0001: push_consent.message may be set only while resolving a pending push decision"},
		"batch": {func(_, task, w *Obj) {
			task.Set("batch", "T-0001")
			task.Set("no_result", []any{py.Obj("worker_id", "w-0001", "summary", "s", "at", "a")})
			w.Set("intended_state", "terminated")
			w.Set("observed_state", "terminated")
		}, "batch T-0001 is finished: create its batch confirmation task (a task of a new note with confirms ['T-0001'], no workers, " +
			"and report_set with their results)"},
	} {
		t.Run(name, func(t *testing.T) {
			candidate := testState(t)
			c.change(candidate, row(candidate, "tasks"), row(candidate, "workers"))
			if got := refusal(t, testState(t), candidate); got != c.want {
				t.Errorf("got %s", got)
			}
		})
	}
	if got := refusal(t, testState(t), nil); got != "candidate rev None does not match current rev 4" {
		t.Error(got)
	}
}

func TestDigest(t *testing.T) {
	state := testState(t)
	text := digest(state, "/nowhere/state.json", digestLimit, nil, "a-")
	if !strings.HasSuffix(text, "\ntasks:\n- T-0001 [None] t | next: None | workers: w-0001 idle") || !strings.Contains(text, "\nuser actions:\n- (none)\n") {
		t.Error(text)
	}
	short := digest(state, "/nowhere/state.json", py.Len(text)-1, nil, "a-")
	if py.Len(short) >= py.Len(text) || !strings.HasSuffix(short, "\n... (truncated; tasks not shown: T-0001; read /nowhere/state.json)") {
		t.Error(short)
	}
}

func TestParseReport(t *testing.T) {
	block := func(json string) string { return "x\n```supervisor-report\r\n" + json + "\n```\n" }
	good := `{"task_id": "T", "worker_id": "w", "status": "done", "summary": "", "artifacts": {}, "blockers": [], "next_action": ""`
	for _, c := range []struct{ text, want string }{
		{"none", "no supervisor-report block found"},
		{block("{"), "invalid JSON in supervisor-report block: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"},
		{block("{}"), "missing fields: ['task_id', 'worker_id', 'status', 'summary', 'artifacts', 'blockers', 'next_action']"},
		{block(good + `, "status": "awaiting_manager"}`), "invalid status 'awaiting_manager'"},
		{block(good + `, "status": "blocked"}`), "status blocked requires at least one blocker"},
		{block(good + `, "subtasks_plan": [{"text": "a\nb"}]}`), "subtasks_plan must be a list of {text, done?} with one-line texts"},
		{block(good + `, "task_id": "U"}`), "task_id 'U' does not match 'T'"},
		{block("{}") + block(good+"}"), ""},
	} {
		if got := parseReport(c.text, "T", nil, false); got.S("error") != c.want || got.V("ok") != (c.want == "") {
			t.Errorf("%q: %s", c.text, jsonLine(got))
		}
	}
}

func TestSettings(t *testing.T) {
	rules, errs := parseFollowUps("## Follow-ups\n### a\n- on: pr\n- text: see {label}\n- close_on: manual\n## B\n### b\n")
	if got := jsonLine(rules); errs != nil || got != `[{"id": "a", "on": "pr", "text": "see {label}", "close_on": "manual"}]` {
		t.Error(got, errs)
	}
	_, errs = parseFollowUps("## Follow-ups\n### A\n- on: x\n- text: {no}\n### a\n- odd: 1\n")
	if want := []string{
		"CLAUDE.md:2: invalid rule id 'A' (use lowercase letters, digits and '-', up to 32 characters)",
		"CLAUDE.md:3: on must be one of ['pr'], got 'x'",
		"CLAUDE.md:4: text may use only {label} and {url}, got ['{no}']",
		"CLAUDE.md:2: rule 'A' is missing 'close_on'",
		"CLAUDE.md:6: unknown key 'odd'",
		"CLAUDE.md:5: rule 'a' is missing 'on'", "CLAUDE.md:5: rule 'a' is missing 'text'", "CLAUDE.md:5: rule 'a' is missing 'close_on'",
	}; !slices.Equal(errs, want) {
		t.Errorf("%q", errs)
	}

	ready, errs := parseMergeReady("## Merge-ready\n### *\n- ci: any\n### Org/Repo\n- review: approved\n")
	if errs != nil {
		t.Fatal(errs)
	}
	for url, want := range map[string]string{
		"https://github.com/org/REPO/pull/1": `{"review": "approved", "ci": "success"}`,
		"https://github.com/org/b/pull/1":    `{"review": "required", "ci": "any"}`,
	} {
		if got := jsonLine(mergeReadyRule(ready, url)); got != want {
			t.Errorf("%s: %s", url, got)
		}
	}

	herdr, errs := parseHerdr("## Herdr\n- max_workers: 1٢\n")
	if got := jsonLine(herdr); errs != nil || got != `{"max_workers": 12}` {
		t.Error(got, errs)
	}
	if _, errs = parseHerdr("## Herdr\n- max_workers: 0\n- x: 1\n"); !slices.Equal(errs, []string{
		"CLAUDE.md:2: max_workers must be a positive integer, got '0'", "CLAUDE.md:3: unknown key 'x' (use ['max_workers', 'worker_path'])"}) {
		t.Errorf("%q", errs)
	}
	if _, errs = parseCloud("## Cloud\n## Cloud\n"); !slices.Equal(errs, []string{"CLAUDE.md:2: duplicate '## Cloud' heading"}) {
		t.Errorf("%q", errs)
	}
}

func TestPRStatus(t *testing.T) {
	rule := mergeReadyDefault()
	for pr, want := range map[string]string{
		`{"state": "OPEN"}`: `{"state": "open", "review": "none", "ci": "none", "ready": true}`,
		`{"state": "OPEN", "isDraft": true, "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}`:           `{"state": "draft", "review": "none", "ci": "success", "ready": false}`,
		`{"state": "OPEN", "reviewDecision": "APPROVED", "statusCheckRollup": [{"context": "c", "state": "PENDING"}]}`:          `{"state": "open", "review": "approved", "ci": "pending", "ready": false}`,
		`{"state": "OPEN", "mergeable": "CONFLICTING", "statusCheckRollup": [{"status": "QUEUED"}, {"conclusion": "FAILURE"}]}`: `{"state": "open", "review": "none", "ci": "failure", "ready": false}`,
	} {
		if got := jsonLine(prStatus(decode(t, pr), rule)); got != want {
			t.Errorf("%s: %s", pr, got)
		}
	}
}

func TestAddSectionLines(t *testing.T) {
	missing := []string{"- b: 2\n"}
	for text, want := range map[string]string{
		"":                             "## H\n\nnote\n\n- b: 2\n",
		"# T\n\n\n":                    "# T\n\n## H\n\nnote\n\n- b: 2\n",
		"## H\n- a: 1":                 "## H\n- a: 1\n- b: 2\n",
		"## H\r\n- a: 1\r\n\r\n## I\n": "## H\r\n- a: 1\r\n- b: 2\n\r\n## I\n",
		"```\n## H\n```\n":             "```\n## H\n```\n\n## H\n\nnote\n\n- b: 2\n",
	} {
		if got, _ := addSectionLines(text, "## H", "note", missing); got != want {
			t.Errorf("%q: %q", text, got)
		}
	}
	if got, err := addMissingLocations("## Locations\n- clone_root: /c\n", "/s/sup/"); err != nil ||
		got != "## Locations\n- clone_root: /c\n- work_root: /s/sup-work\n- worktree_root: ~/.claude-worktrees\n" {
		t.Error(got, err)
	}
	if got, _ := addMissingHerdr("## Herdr\n", "/bin", "/shims"); got != "## Herdr\n- max_workers: 8\n- worker_path: /shims:/bin\n" {
		t.Error(got)
	}
}

func TestOwnTerminals(t *testing.T) {
	terminals := []any{py.Obj("name", "a-w-0001"), py.Obj("name", "w-0001"), py.Obj("name", "mine"), py.Obj("name", nil)}
	if got := jsonLine(ownTerminals(terminals, "a-")); got != `[{"name": "w-0001"}, {"name": null}, {"name": "mine"}, {"name": null}]` {
		t.Error(got)
	}
}
