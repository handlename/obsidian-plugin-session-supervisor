package supervisor

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	testUID  = "20261110_090001"
	testNote = "---\nuid: \"" + testUID + "\"\ntitle: \"t\"\ncreated_at: 2026-11-10 09:00:00\ntags: [\"supervised\"]\n" +
		"started_at: null\ncompleted_at: null\nstatus: \"in progress\"\nassignee: \"agent\"\nsummary: null\ntask_id: \"T-0020\"\n---\n" +
		"## 概要\n\nfix the year\n\n## 完了条件\n\n\n## サブタスク\n\n\n## アクション\n\n\n## 成果物\n\n\n## 完了報告\n\n\n## ログ\n\n"
	storedState = `{"history": [], "projects": [], "rev": 0, "schema_version": 3, "updated_at": null,
"supervisor": {"dir": "/sv", "last_action_number": 0, "last_project_number": 0, "note_journal": null, "note_warnings": {},
 "session_ids": [], "termination_consent": null},
"tasks": [{"created_at": "2026-10-17T11:00:00+09:00", "id": "T-0020", "next_action": "", "note": "2026/11/20261110_090001.md",
 "note_seen": {"art_sha": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945", "assignee": "agent", "doc_shas": null,
  "status": "in progress", "ua_sha": "01ba4719c80b6fe911b091a7c05124b64eeece964e09c058ef8f9805daca546b"},
 "push_consent": null, "uid": "20261110_090001", "worker_ids": ["w-0020"]}],
"workers": [{"base_branch": "main", "branch": "claude/x", "cwd": "/repo/a", "delivery": "commit", "handle": "w-0020", "id": "w-0020",
 "intended_state": "running", "kind": "git", "last_report": null, "observed_at": "2026-10-17T11:00:00+09:00", "observed_state": "idle",
 "runtime": "herdr", "session_id": "9551892f-c722-50a3-a524-44097d1b6d03", "started_by": "s", "task_id": "T-0020", "title": "w",
 "worktree_path": "/repo/a/.claude/worktrees/x"}]}`
)

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

func read(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// committedDir is a directory with one running task; it returns the paths of its state and its note.
func committedDir(t *testing.T) (dir, state, note string) {
	dir = t.TempDir()
	state, note = filepath.Join(dir, "state.json"), filepath.Join(dir, "vault", newNotePath(testUID))
	write(t, state, storedState)
	write(t, note, testNote)
	return dir, state, note
}

func logOp(text string) string {
	return `{"` + testUID + `": [{"op": "log", "text": "` + text + `"}]}`
}

// tryCommit commits the current state with the ops, like the command line does.
func tryCommit(dir, state, name, ops string) (int, error) {
	candidate, notes := filepath.Join(dir, name+".json"), filepath.Join(dir, name+".notes.json")
	data, err := os.ReadFile(state)
	if err != nil {
		return 0, err
	}
	if err := errors.Join(os.WriteFile(candidate, data, 0o644), os.WriteFile(notes, []byte(ops), 0o644)); err != nil {
		return 0, err
	}
	return cmdCommit(map[string]any{"state": state, "candidate": candidate, "notes": notes})
}

// prepared is a commit of a log line that has not written anything yet.
func prepared(t *testing.T, state, text string) *commit {
	t.Helper()
	notes := state + ".notes"
	write(t, notes, logOp(text))
	c, err := prepareCommit(state, state, notes, decode(t, read(t, state)))
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func tempFiles(t *testing.T, dir string) []string {
	t.Helper()
	found, err := filepath.Glob(filepath.Join(dir, ".tmp-*"))
	if err != nil {
		t.Fatal(err)
	}
	return found
}

func quiet(t *testing.T) {
	out := Stdout
	Stdout = io.Discard
	t.Cleanup(func() { Stdout = out })
}

func TestDirLockExcludes(t *testing.T) {
	dir := t.TempDir()
	// The lock that state_tool.py takes.
	other, err := os.Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := syscall.Flock(int(other.Fd()), syscall.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	var running, entered atomic.Int32
	var wait sync.WaitGroup
	for range 10 {
		wait.Go(func() {
			err := withDirLock(dir, func() error {
				if running.Add(1) != 1 {
					t.Error("two holders of the lock")
				}
				time.Sleep(time.Millisecond)
				entered.Add(1)
				running.Add(-1)
				return nil
			})
			if err != nil {
				t.Error(err)
			}
		})
	}
	time.Sleep(50 * time.Millisecond)
	if n := entered.Load(); n != 0 {
		t.Errorf("%d entered while another process held the lock", n)
	}
	other.Close()
	wait.Wait()
	if n := entered.Load(); n != 10 {
		t.Errorf("%d entered", n)
	}
}

// Of the commits with the same candidate one wins, and no commit that succeeded is lost.
func TestConcurrentCommits(t *testing.T) {
	quiet(t)
	dir, state, note := committedDir(t)
	write(t, filepath.Join(dir, "same.json"), storedState)
	var won atomic.Int32
	var wait sync.WaitGroup
	for range 8 {
		wait.Go(func() {
			_, err := cmdCommit(map[string]any{"state": state, "candidate": filepath.Join(dir, "same.json")})
			if err == nil {
				won.Add(1)
			} else if !strings.Contains(err.Error(), "candidate rev 0 does not match current rev 1") {
				t.Error(err)
			}
		})
	}
	wait.Wait()
	if n := won.Load(); n != 1 {
		t.Fatalf("%d commits of one candidate succeeded", n)
	}
	const writers = 6
	for i := range writers {
		wait.Go(func() {
			name := fmt.Sprintf("writer-%d", i)
			for {
				_, err := tryCommit(dir, state, name, logOp(name))
				if err == nil {
					return
				}
				if !strings.Contains(err.Error(), "does not match current rev") {
					t.Error(err)
					return
				}
			}
		})
	}
	wait.Wait()
	if rev := decode(t, read(t, state)).V("rev"); !py.Equal(rev, writers+1) {
		t.Errorf("rev %v", rev)
	}
	text := read(t, note)
	for i := range writers {
		if n := strings.Count(text, fmt.Sprintf("writer-%d ", i)); n != 1 {
			t.Errorf("writer-%d is %d times in the note", i, n)
		}
	}
	if left := tempFiles(t, dir); left != nil {
		t.Errorf("left %v", left)
	}
}

func TestCommitReplaysTheJournal(t *testing.T) {
	quiet(t)
	dir, state, note := committedDir(t)
	// It stops between state.json and the notes.
	c := prepared(t, state, "lost?")
	if _, err := writeState(state, c.stateNew); err != nil {
		t.Fatal(err)
	}
	if read(t, note) != testNote {
		t.Fatal("the note was written before the state")
	}
	write(t, note, testNote+"- the user's line\n")
	if _, err := tryCommit(dir, state, "next", "{}"); err != nil {
		t.Fatal(err)
	}
	if text := read(t, note); !strings.Contains(text, "lost? ^sv-log-r1-0") || !strings.Contains(text, "the user's line") {
		t.Error(text)
	}
}

// A note that cannot be written is tried once more by each of the next two commits.
func TestCommitCarriesAFailedWrite(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("root can write everywhere")
	}
	dir, state, note := committedDir(t)
	c := prepared(t, state, "x")
	folder := filepath.Dir(note)
	t.Cleanup(func() { os.Chmod(folder, 0o755) })
	if err := os.Chmod(folder, 0o555); err != nil {
		t.Fatal(err)
	}
	result, err := c.write()
	if err != nil || !py.Equal(result.V("notes_failed"), []any{newNotePath(testUID)}) {
		t.Fatal(jsonLine(result), err)
	}
	out := Stdout
	t.Cleanup(func() { Stdout = out })
	for tries := 1; tries <= 2; tries++ {
		var printed bytes.Buffer
		Stdout = &printed
		if _, err := tryCommit(dir, state, "next", "{}"); err != nil {
			t.Fatal(err)
		}
		journal := decode(t, read(t, state)).O("supervisor").O("note_journal")
		if tries == 1 && (journal == nil || !py.Equal(journal.L("entries")[0].(*Obj).V("tries"), 1) || strings.Contains(printed.String(), "warnings")) {
			t.Error("not carried", printed.String())
		}
		if tries == 2 && (journal != nil || !strings.Contains(printed.String(), "dropped the unwritten changes of rev 1 after 2 tries ([Errno 13] Permission denied: ")) {
			t.Error("not dropped", printed.String())
		}
	}
	if read(t, note) != testNote {
		t.Error("the note changed")
	}
}

func TestCommitMeetsTheUsersChange(t *testing.T) {
	_, state, note := committedDir(t)
	c := prepared(t, state, "x")
	write(t, note, strings.Replace(testNote, "fix the year", "fix the year (edited)", 1))
	if _, err := c.write(); err != nil {
		t.Fatal(err)
	}
	if text := read(t, note); !strings.Contains(text, "(edited)") || !strings.Contains(text, "x ^sv-log-r1-0") {
		t.Error(text)
	}
	c = prepared(t, state, "y")
	if err := os.Remove(note); err != nil {
		t.Fatal(err)
	}
	result, err := c.write()
	if err != nil || len(result.L("notes_failed")) != 1 || py.Exists(note) {
		t.Error(jsonLine(result), err)
	}
}

func TestCommitThatIsRefusedWritesNothing(t *testing.T) {
	quiet(t)
	dir, state, note := committedDir(t)
	for _, ops := range []string{"[]", `{"` + testUID + `": [{"op": "nope"}]}`, `{"none": [{"op": "log", "text": "x"}]}`,
		`{"` + testUID + `": [{"op": "create"}, {"op": "create"}]}`, `{"` + testUID + `": [{"op": "log", "text": "` + "```" + `\nopen"}, {"op": "done_when_set", "text": "` + "```" + `\nopen"}]}`} {
		if _, err := tryCommit(dir, state, "next", ops); err == nil {
			t.Errorf("accepted %s", ops)
		}
	}
	if read(t, state) != storedState || read(t, note) != testNote || tempFiles(t, dir) != nil {
		t.Error("something was written")
	}
}

func TestWriteAtomic(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "a", "b", "x.md")
	if err := writeNote(path, "one"); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := writeNote(path, "二"); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm() != 0o600 || read(t, path) != "二" || tempFiles(t, filepath.Dir(path)) != nil {
		t.Error(info, err)
	}
	// As in Python, the temporary file stays when only the rename fails.
	if err := os.MkdirAll(filepath.Join(dir, "taken", "x"), 0o755); err != nil {
		t.Fatal(err)
	}
	err = writeAtomic(filepath.Join(dir, "taken"), "x")
	if !errors.Is(err, syscall.EISDIR) || len(tempFiles(t, dir)) != 1 {
		t.Error(err, tempFiles(t, dir))
	}
	if err := writeNote(filepath.Join(path, "y.md"), "x"); py.OSError(err) != "[Errno 17] File exists: "+py.Repr(path) {
		t.Error(err)
	}
	defer func() {
		want := `UnicodeEncodeError: 'utf-8' codec can't encode character '\ud83d' in position 2: surrogates not allowed`
		if problem := fmt.Sprint(recover()); problem != want {
			t.Error(problem)
		}
	}()
	writeAtomic(path, "é\uFFFD\xed\xa0\xbd")
}

func TestUserTransition(t *testing.T) {
	values := func(s string) *Obj {
		f := strings.Split(s, "/")
		o := py.Obj("status", f[0], "assignee", f[1], "ua_sha", "u", "art_sha", "a", "doc_shas", `{"概要": "1"}`)
		if len(f) > 2 {
			o.Set(f[2], `{"概要": "2"}`)
		}
		return o
	}
	for _, c := range []struct {
		seen, cur, ctx, event string
		row                   any
	}{
		{"in progress/agent", "in progress/agent", "", "none", 0},
		{"in progress/user", "in progress/user", "open_ua", "none", 10},
		{"in progress/agent", "in progress/user", "active", "pause", 5},
		{"in progress/agent", "pending/user", "", "pause", 7},
		{"in progress/user", "backlog/user", "active", "pause", 6},
		{"in progress/user", "in progress/agent", "", "resume", 11},
		{"in progress/agent", "backlog/agent", "", "restore", 12},
		{"in progress/user", "done/user", "confirmable", "confirm", 13},
		{"in progress/user", "done/user", "", "cancel", 15},
		{"in progress/user", "done/user", "project", "confirm", 14},
		{"in progress/user", "in progress/agent", "project done_proposed", "reject_done", 24},
		{"done/agent", "in progress/user", "project", "reject_done", 21},
		{"done/agent", "done/user", "", "confirm", 13},
		{"done/user", "backlog/agent", "", "reopen", 16},
		{"done/user", "done/agent", "", "restore", 20},
		{"done/user", "in progress/user", "", "invalid", nil},
		{"in progress/agent", "archived/agent", "", "cancel", 17},
		{"in progress/agent", "archived/agent", "project", "close", 18},
		{"archived/user", "backlog/agent", "", "invalid", 19},
		{"pending/user", "backlog/agent", "stub", "reopen", 16},
		{"in progress/agent", "waiting/external", "", "wait", 28},
		{"waiting/external", "in progress/external", "active", "pause", 5},
		{"in progress/agent", "in progress/external", "", "invalid", 4},
		{"in progress/agent", "waiting/user", "project", "invalid", 4},
		{"in progress/agent", "pending/agent", "", "invalid", 4},
		{"in progress/agent", "in progress/agent", "duplicate", "invalid", 4},
		{"pending/user", "in progress/agent", "pause", "resume", 8},
		{"pending/user", "backlog/user", "pause", "none", 9},
		{"in progress/agent", "in progress/agent/art_sha", "", "artifacts_edit", 22},
		{"in progress/agent", "in progress/agent/art_sha", "broken", "artifacts_broken", 23},
		{"in progress/agent", "in progress/agent/doc_shas", "project", "project_edit", 26},
	} {
		on := func(word string) bool { return slices.Contains(strings.Split(c.ctx, " "), word) }
		ctx := py.Obj("tracked", true, "live", !on("stub"), "kind", "task", "hold", nil, "artifacts_ok", !on("broken"))
		for _, word := range []string{"active", "open_ua", "confirmable", "done_proposed", "duplicate"} {
			ctx.Set(word, on(word))
		}
		if on("project") {
			ctx.Set("kind", "project")
		}
		if on("pause") {
			ctx.Set("hold", "pause")
		}
		got := userTransition(values(c.seen), values(c.cur), ctx).(*Obj)
		if got.V("event") != c.event || got.V("row") != c.row {
			t.Errorf("%s -> %s (%s): %s", c.seen, c.cur, c.ctx, jsonLine(got))
		}
	}
	for cur, event := range map[string]string{"backlog/agent": "pickup", "backlog/user": "none", "done/agent": "invalid"} {
		if got := userTransition(nil, values(cur), py.Obj("tracked", false)).(*Obj); got.V("event") != event {
			t.Errorf("untracked %s: %s", cur, jsonLine(got))
		}
	}
	// A status change leaves an artifact change for the next scan.
	ack := userTransition(values("in progress/agent"), values("backlog/user/art_sha"), py.Obj("tracked", true, "live", true, "kind", "task")).(*Obj).O("ack")
	if ack.V("art_sha") != "a" || ack.V("status") != "backlog" {
		t.Error(jsonLine(ack))
	}
}

func TestRemovedForms(t *testing.T) {
	state := decode(t, `{"tasks": [{"id": "T-1", "awaiting_read": []}, 1], "workers": [{"id": "w-1", "intended_state": "running"},
		{"id": "w-2", "last_report": {"read_confirmed": true}}], "projects": [{"id": "P-1", "manager": {"intended_state": "running"}}]}`)
	got := strings.Join(removedFormErrors(state), "\n")
	for _, want := range []string{"task T-1: awaiting_read was", "worker w-1: a running", "worker w-2: last_report.read_confirmed was", "project P-1: manager: a running"} {
		if !strings.Contains(got, want) {
			t.Errorf("no %q in\n%s", want, got)
		}
	}
}

func TestDoneMark(t *testing.T) {
	for text, want := range map[string]bool{
		"<!-- sv ask done=2026-01-02 r12 -->": true, "done=x r12\t": true, "done=x r12": false, "done=x r123 ": false, "done=x  r12 ": false,
		"undone=x r12 ": false, "済done=x r12 ": false, "done= r12 ": false, "undone=x done=x r12 ": true, `{"r":12}`: true, `"r":12,`: true, `"r": 12,`: false,
	} {
		if doneMarkOf(text, "12") != want {
			t.Errorf("%q", text)
		}
	}
}

func TestNumberNoteOps(t *testing.T) {
	ops := decode(t, `{"b": [{"op": "ua_add", "ua": {"kind": "req"}}, {"op": "st_add"}], "a": [{"op": "ua_add", "ua": {"kind": "ask"}},
		{"op": "ua_add", "ua": {"id": "UA-0001"}}, {"op": "art_add", "items": [{}, {"n": 9}, {}]}]}`)
	before := jsonLine(ops)
	got, err := numberNoteOps(ops, 7, py.Obj("a", 2))
	want := `{"a": [{"op": "ua_add", "ua": {"kind": "ask", "id": "UA-0007"}}, {"op": "ua_add", "ua": {"id": "UA-0001"}}, ` +
		`{"op": "art_add", "items": [{"n": 3}, {"n": 9}, {"n": 10}]}], "b": [{"op": "ua_add", "ua": {"kind": "req", "id": "AA-0008"}}, {"op": "st_add", "st": {"id": "ST-0009"}}]}`
	if err != nil || jsonLine(got) != want || jsonLine(ops) != before {
		t.Errorf("%v %s", err, jsonLine(got))
	}
}

func TestSmallRules(t *testing.T) {
	start := py.Time{Time: time.Date(2026, 12, 31, 23, 59, 59, 0, time.UTC)}
	if got := freeUID(start, map[string]bool{"20261231_235959": true}); got != "20270101_000000" {
		t.Error(got)
	}
	if got := projectTags("#a, b　##a supervised,,task"); !slices.Equal(got, []string{"a", "b"}) {
		t.Error(got)
	}
	if got := formatNow("2026-01-02T15:04:05+09:00", "YYYY/MM/DD HH時mm:ss"); got != "2026/01/02 15時04:05" {
		t.Error(got)
	}
	for url, want := range map[string]string{"HTTPS://github.com/o/r/pull/12/": "o/r#12", "https://github.com/o/r/pull/x": "https://github.com/o/r/pull/x"} {
		if got := followUpLabel(py.Obj("label", " "), url); got != want {
			t.Error(got)
		}
	}
	current := decode(t, `{"tasks": [{"id": "T-1", "artifacts": [{"kind": "pr", "url": "a"}]}]}`)
	candidate := decode(t, `{"tasks": [{"id": "T-1", "artifacts": [{"kind": "pr", "url": "a"}, {"kind": "pr", "url": "b"}, {"kind": "ci", "url": "c"}, {"kind": "pr", "url": "b"}]}]}`)
	if got := newPRURLs(current, candidate); !slices.Equal(got, [][2]string{{"T-1", "b"}}) {
		t.Error(got)
	}
}

func TestCost(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "s.jsonl")
	response := func(id, model string, output int) string {
		return fmt.Sprintf(`{"type":"assistant","message":{"id":"%s","model":"%s","usage":{"output_tokens":%d}}}`, id, model, output)
	}
	total := func(usd string) string {
		return `{"type":"cost-state","sessionId":"s","totalCostUSD":` + usd + `}`
	}
	late := response("m2", "claude-opus-5-6-20250101", 100_000)
	for _, c := range []struct {
		lines     []string
		sub       string
		usd       any
		estimated bool
		gap       string
	}{
		{[]string{late, total("5.0")}, "", 5.0, false, ""},
		{[]string{total("5.0"), late}, "", 5.0, true, ""},
		{[]string{total("0.5"), late}, "", 2.0, true, ""},
		{[]string{response("m2", "claude-opus-5-6", 1), late, "{\xff"}, "", 2.0, true, ""},
		{[]string{late}, response("m3", "claude-haiku-4-5", 1_000_000), 7.0, true, ""},
		{[]string{response("m1", "claude-new-9", 1)}, "", nil, false, "price"},
		{[]string{`{"type":"user"}`}, "", nil, false, "usage"},
	} {
		write(t, path, strings.Join(c.lines, "\r\n"))
		write(t, filepath.Join(dir, "s", "subagents", "a.jsonl"), c.sub)
		usd, estimated, gap, err := sessionCost(path)
		if err != nil || !py.Equal(usd, c.usd) || estimated != c.estimated || (gap != nil) != (c.gap != "") || gap != nil && gap.reason != c.gap {
			t.Errorf("%q: %v %v %v %v", c.lines, usd, estimated, gap, err)
		}
	}
	// Values that differ in the last digit when Go fuses a product with a sum, or when the sum is not compensated.
	usage := decode(t, `{"model": "claude-haiku-5-5", "usage": {"input_tokens": 1410684, "output_tokens": 6748, "inference_geo": "us",
		"server_tool_use": {"web_search_requests": 3}}}`)
	if usd, ok := requestCost(usage); !ok || jsonLine(usd) != "0.8244332000000001" {
		t.Error(usd, ok)
	}
	if got := pySum(slices.Repeat([]float64{0.1}, 10)); got != 1 {
		t.Error(got)
	}
}

func TestNoteProps(t *testing.T) {
	conf, errs := parseNoteProps("## Note props\n- done: para=Archive, completed_at={now}, aliases=\n- now_format: YYYY-MM-DD\n")
	if got := jsonLine(dateProps("done", "2026-01-02T03:04:05+09:00", conf)); errs != nil || got != `{"para": "Archive", "completed_at": "2026-01-02", "aliases": null}` {
		t.Error(got, errs)
	}
	if got := jsonLine(resetProps(py.Obj("para", "Archive", "completed_at", "x", "archived_at", nil), conf)); got != `{"completed_at": null, "para": "Project"}` {
		t.Error(got)
	}
	for _, bad := range []string{"- done: status=x", "- done: para", "- x: 1", "- now_format: %Y", "- done:\n- done:", "## Note props"} {
		if _, errs := parseNoteProps("## Note props\n" + bad + "\n"); len(errs) != 1 {
			t.Errorf("%q: %q", bad, errs)
		}
	}
}

func TestNotesScan(t *testing.T) {
	dir, state, note := committedDir(t)
	write(t, filepath.Join(dir, "vault", "new.md"), "---\ntitle: \"n\"\ntags: [\"supervised\"]\nstatus: \"backlog\"\nassignee: \"agent\"\n---\n## 概要\n\ndo it\n")
	write(t, filepath.Join(dir, "vault", ".trash", "new.md"), read(t, note))
	vault, texts, uids, err := vaultIndex(state)
	if err != nil {
		t.Fatal(err)
	}
	s := decode(t, storedState)
	texts.Set(newNotePath(testUID), strings.Replace(testNote, "in progress", "archived", 1))
	scan, err := notesScan(s, texts, uids, vault)
	if err != nil || len(scan.L("events")) != 2 || len(scan.L("warnings")) != 0 {
		t.Fatal(jsonLine(scan), err)
	}
	first, second := scan.L("events")[0].(*Obj), scan.L("events")[1].(*Obj)
	if first.V("event") != "cancel" || second.V("event") != "pickup" || second.V("request") != "do it" || len(second.S("proposed_uid")) != 15 {
		t.Error(jsonLine(scan))
	}
}

func TestDigestNeverFails(t *testing.T) {
	out := Stdout
	t.Cleanup(func() { Stdout = out })
	dir := t.TempDir()
	write(t, filepath.Join(dir, "bad.json"), "{")
	write(t, filepath.Join(dir, "old.json"), `{"schema_version": 2}`)
	for name, want := range map[string]string{"none.json": "(FileNotFoundError: [Errno 2] No such file or directory: '", "old.json": "is not a schema_version 3 state); use",
		"bad.json": "(JSONDecodeError: Expecting property name enclosed in double quotes: line 1 column 2 (char 1))"} {
		var printed bytes.Buffer
		Stdout = &printed
		code, err := cmdDigest(map[string]any{"state": filepath.Join(dir, name)})
		if code != 0 || err != nil || !strings.HasPrefix(printed.String(), "[session-supervisor] state not readable at ") || !strings.Contains(printed.String(), want) {
			t.Error(name, code, err, printed.String())
		}
	}
}

// JSON and frontmatter can hold a lone surrogate, which is no UTF-8: it is refused, not printed.
func TestLoneSurrogateIsNotPrinted(t *testing.T) {
	_, state, note := committedDir(t)
	write(t, note, strings.Replace(read(t, note), `title: "t"`, `title: "a\ud83d b"`, 1))
	for _, c := range []struct {
		argv []string
		code int
		want string
	}{
		{[]string{"note-show", "--state", state, "--uid", testUID}, 1, "surrogates not allowed"},
		{[]string{"digest", "--state", state}, 0, "state not readable"},
	} {
		if code, out := cli(t, c.argv...); code != c.code || !strings.Contains(out, c.want) || !utf8.ValidString(out) {
			t.Errorf("%v: %d %q", c.argv, code, out)
		}
	}
}
