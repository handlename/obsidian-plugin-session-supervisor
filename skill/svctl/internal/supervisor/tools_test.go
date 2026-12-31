package supervisor

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func TestOutdatedKanbans(t *testing.T) {
	if got := outdatedKanbans(dashboardText("_templates", "", waitsShared)); got != "" {
		t.Errorf("the current dashboard is outdated: %s", got)
	}
	for text, want := range map[string]string{
		"mine\n": "",
		dashboardText("_templates", "", waitsOwn):                                              "retired",
		dashboardText("_templates", "", waitsNone):                                             "not shown",
		strings.ReplaceAll(dashboardText("_templates", "", waitsShared), "waiting_for, ", ""):  "waiting_for",
		"#### 外部の対応待ち\u3000\n" + dashboardText("_templates", "", waitsShared):                  "retired",
		"x ## 外部の対応待ち\n" + strings.ReplaceAll(dashboardText("", "sv1", waitsShared), "x", "x"): "",
	} {
		if got := outdatedKanbans(text); !strings.Contains(got, want) || (got == "") != (want == "") {
			t.Errorf("%.60q: got %q, want %q", text, got, want)
		}
	}
}

func TestMigratedProjectNote(t *testing.T) {
	current := projectTasksSection()
	for _, waits := range []string{waitsOwn, waitsNone} {
		old := kanbanSection(waits)
		for _, c := range []struct {
			before, after string
			migrated      bool
		}{
			{"", "", true}, {"a\n", "\n\n## ログ\n", true}, {"a\n", "\n# x", true},
			{"a", "", false},               // not at the start of a line
			{"", "\n### mine\n", false},    // the user added to the section
			{"", "text\n\n## ログ\n", false}, // likewise
		} {
			want := c.before + old + c.after
			if c.migrated {
				want = c.before + current + c.after
			}
			if got := migratedProjectNote(c.before + old + c.after); got != want {
				t.Errorf("%s between %q and %q: migrated is not %v", waits, c.before, c.after, c.migrated)
			}
		}
	}
}

func TestPathHelpers(t *testing.T) {
	for in, want := range map[string]string{"": ".", ".": ".", "./a//b/": "a/b", "/": "/", "//a": "//a", "///a/./b": "/a/b", "a/../b": "a/../b"} {
		if got := pathText(in); got != want {
			t.Errorf("pathText(%q) = %q, want %q", in, got, want)
		}
	}
	for in, want := range map[string]string{"a.svg": ".svg", "a.tar.gz": ".gz", ".png": "", "..a": "", "..a.md": ".md", "a": "", "a.": "."} {
		if _, got := splitExt(in); got != want {
			t.Errorf("splitExt(%q) = %q, want %q", in, got, want)
		}
	}
	file := filepath.Join(t.TempDir(), "f")
	os.WriteFile(file, nil, 0o600)
	if err := makeDirs(file); err == nil || !strings.HasPrefix(py.OSError(err), "[Errno 17] File exists") {
		t.Errorf("makeDirs over a file: %v", err)
	}
}

func TestAttachNameError(t *testing.T) {
	for name, ok := range map[string]bool{"a.svg": true, "日本 1.PNG": true, "r.html": true, "x.md": true, "a.txt": false, ".svg": false,
		"..a.svg": false, "a#b.svg": false, "a:b.svg": false, "a\x01.svg": false, `a\b.svg`: false} {
		if got := attachNameError(name); (got == "") != ok {
			t.Errorf("%q: %q", name, got)
		}
	}
}

func TestObserveTarget(t *testing.T) {
	for _, c := range []struct{ purpose, pairs, want string }{
		{"kind", `dirs=["/a","/b"]`, ""},
		{"kind", `dirs=["a"]`, "must be an absolute path"},
		{"kind", `dirs=[]`, "JSON array of strings"},
		{"kind", `dirs=["/a",1]`, "JSON array of strings"},
		{"kind", "", "kind needs --target dirs=..."},
		{"base", "repo=/r", ""},
		{"base", "repo=/r repo=", ""}, // an empty value keeps the one before
		{"base", "repo=/r branch=-D", "must not start with a dash"},
		{"base", "repo=/r pr=1", "base takes repo=..., branch=..."},
		{"locate", `clone_root=/c names=["r/x"]`, "is not a repository or owner name"},
		{"locate", `clone_root=/c names=["r"] owner=..`, "is not a repository or owner name"},
	} {
		_, err := observeTarget(c.purpose, strings.Fields(c.pairs))
		if (err == nil) != (c.want == "") || err != nil && !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s %s: %v, want %q", c.purpose, c.pairs, err, c.want)
		}
	}
}

func TestObserveFacts(t *testing.T) {
	answers := func(outputs map[string]Result) commandRunner {
		return func(c Command) (Result, error) {
			for prefix, result := range outputs {
				if strings.HasPrefix(strings.Join(c.Argv, " "), prefix) {
					return result, nil
				}
			}
			return Result{Code: 1, Stderr: "failed\n"}, nil
		}
	}
	target := py.Obj("repo", "/r", "worktree", "/r", "branch", "b", "base_branch", "origin/main")
	for _, c := range []struct {
		name, purpose string
		run           commandRunner
		want          string
	}{
		{"no pull request is a fact", "pr-state", answers(map[string]Result{"gh pr view": {Code: 1, Stderr: `no pull requests found for branch "b"`}}),
			`[{"ok": true, "state": null, "url": null, "head_ref_name": null}, []]`},
		{"another failure is not", "pr-state", answers(nil),
			`[{"ok": false, "state": null, "url": null, "head_ref_name": null}, ["gh pr view b --json state,url,headRefName exited with 1: failed"]]`},
		{"no origin is a fact", "verify-remote", answers(nil), `[{"remote_sha": null, "ahead_by": null, "files": null}, []]`},
		{"compare without files", "verify-remote", answers(map[string]Result{"git -C /r remote": {Stdout: "git@github.com:o/r.git\n"},
			"git -C /r ls-remote": {Stdout: "abc\trefs/heads/b\n"}, "gh api repos/o/r/compare/main...b": {Stdout: `{"ahead_by": 2}`}}),
			`[{"remote_sha": "abc", "ahead_by": 2, "files": null}, []]`},
		{"a timeout", "base", func(Command) (Result, error) { return Result{}, ErrTimeout },
			`[{"base_branch": null, "branch_head": null}, ["git -C /r symbolic-ref --short refs/remotes/origin/HEAD: Command '['git', '-C', '/r', ` +
				`'symbolic-ref', '--short', 'refs/remotes/origin/HEAD']' timed out after 60 seconds", "git -C /r rev-parse --verify refs/heads/b: Command ` +
				`'['git', '-C', '/r', 'rev-parse', '--verify', 'refs/heads/b']' timed out after 60 seconds"]]`},
	} {
		facts, problems, err := observeFacts(c.purpose, target, c.run)
		if got := jsonLine([]any{facts, problems}); err != nil || got != c.want {
			t.Errorf("%s: %v\n got %s\nwant %s", c.name, err, got, c.want)
		}
	}
	if _, _, err := observeFacts("pr-state", target, answers(map[string]Result{"gh": {Stdout: "{bad"}})); err == nil {
		t.Error("output that is no JSON must fail")
	}
}

func TestResolveWikilinks(t *testing.T) {
	vault := t.TempDir()
	for _, name := range []string{"b/x.md", "a/c/x.md", "c/x.md", "y.png", ".hidden/z.md"} {
		os.MkdirAll(filepath.Join(vault, filepath.Dir(name)), 0o755)
		os.WriteFile(filepath.Join(vault, name), nil, 0o600)
	}
	got := []string{}
	for _, link := range objects(resolveWikilinks(vault, "[[x]] [[a/c/x|t]] [[y.png#h]] [[z]] [[ x ]]")) {
		got = append(got, link.S("link")+"="+strings.TrimPrefix(link.S("path"), vault+"/"))
	}
	if want := []string{"x=b/x.md", "a/c/x=a/c/x.md", "y.png=y.png", "z="}; !slices.Equal(got, want) {
		t.Errorf("got %q, want %q", got, want)
	}
}

// cli runs one command line in a home of its own, with only git on PATH.
func cli(t *testing.T, argv ...string) (code int, out string) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	saved := []any{Stdout, Stderr, SkillDir}
	Stdout, Stderr = &stdout, &stderr
	SkillDir, _ = filepath.Abs("../../..")
	defer func() { Stdout, Stderr, SkillDir = os.Stdout, os.Stderr, saved[2].(string) }()
	code = Main(argv)
	return code, stdout.String() + stderr.String()
}

// setupDir makes a supervisor directory by `setup`, with roots beside it.
func setupDir(t *testing.T) (root, dir string) {
	t.Helper()
	root = py.RealPath(t.TempDir())
	git, err := exec.LookPath("git")
	if err != nil {
		t.Skip("needs git")
	}
	bin := filepath.Join(root, "bin")
	os.MkdirAll(bin, 0o755)
	os.Symlink(git, filepath.Join(bin, "git"))
	t.Setenv("PATH", bin)
	t.Setenv("HOME", root)
	// Not HOME alone: git also reads $XDG_CONFIG_HOME, where the user may have set up commit signing.
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	t.Setenv("GIT_CONFIG_GLOBAL", filepath.Join(root, "gitconfig"))
	os.WriteFile(filepath.Join(root, "gitconfig"), []byte("[user]\nname = x\nemail = x@example.invalid\n"), 0o600)
	dir = filepath.Join(root, "sup")
	if code, out := cli(t, "setup", "--dir", dir); code != 0 || strings.Count(out, "created: ") != 8 {
		t.Fatalf("setup: %d %s", code, out)
	}
	md := "## Locations\n- clone_root: " + root + "/src\n- work_root: " + root + "/work\n- worktree_root: " + root + "/trees\n- advisor: " + root + "/bin\n"
	os.WriteFile(filepath.Join(dir, "CLAUDE.md"), []byte(md), 0o600)
	return root, dir
}

func expect(t *testing.T, wantCode int, want string, argv ...string) string {
	t.Helper()
	code, out := cli(t, argv...)
	if code != wantCode || !strings.Contains(out, want) {
		t.Errorf("%q: %d %s\nwant %d %s", argv, code, out, wantCode, want)
	}
	return out
}

func TestSetupKeepsWhatIsThere(t *testing.T) {
	_, dir := setupDir(t)
	if _, err := os.Stat(filepath.Join(dir, "sv.sh")); err == nil {
		t.Error("a new directory has sv.sh")
	}
	settings := filepath.Join(dir, ".claude/settings.json")
	os.WriteFile(settings, []byte(`{"model": "sonnet", "hooks": {"PreToolUse": [{"matcher": "x", "hooks": []}]}}`), 0o600)
	os.WriteFile(filepath.Join(dir, "sv.sh"), []byte("old"), 0o600)
	out := expect(t, 0, "updated: "+settings, "setup", "--dir", dir)
	if !strings.Contains(out, "updated: "+dir+"/sv.sh") || !strings.Contains(out, "exists: "+dir+"/state.json") {
		t.Error(out)
	}
	text, _ := os.ReadFile(settings)
	if !strings.Contains(string(text), `"model": "sonnet"`) || !strings.Contains(string(text), `"matcher": "x"`) {
		t.Errorf("setup dropped an entry: %s", text)
	}
	if out := expect(t, 0, "", "setup", "--dir", dir); strings.Contains(out, "updated: ") {
		t.Errorf("a second run changed something: %s", out)
	}
	os.WriteFile(settings, []byte(`{"hooks": []}`), 0o600)
	expect(t, 1, "hooks.SessionStart must be a list of hook entries; fix it and rerun setup", "setup", "--dir", dir)
	os.Mkdir(filepath.Join(dir, ".git"), 0o755)
	expect(t, 1, "is inside a git repository", "setup", "--dir", dir)
}

func TestWorktrees(t *testing.T) {
	root, dir := setupDir(t)
	repo, md := filepath.Join(root, "src/repo-a"), filepath.Join(dir, "CLAUDE.md")
	for _, argv := range [][]string{{"init", "-q", "-b", "main", repo}, {"-C", repo, "commit", "-q", "--allow-empty", "-m", "x"}} {
		if out, err := exec.Command("git", argv...).CombinedOutput(); err != nil {
			t.Fatalf("%v: %s", err, out)
		}
	}
	prepare := []string{"prepare-worktree", "--claude-md", md, "--repo", repo, "--base", "main", "--branch"}
	tree := root + "/trees/repo-a/one"
	expect(t, 0, `{"status": "created", "path": "`+tree+`"`, append(prepare, "c/one")...)
	expect(t, 0, `{"status": "exists"`, append(prepare, "c/one")...)
	expect(t, 1, "exists and is not a worktree of", append(prepare, "c/two", "--slug", "one")...)
	expect(t, 1, "is not a valid branch name", append(prepare, "a..b")...)
	expect(t, 1, "slug '..' must be", append(prepare, "q", "--slug", "..")...)

	remove := []string{"remove-worktree", "--claude-md", md, "--path"}
	os.WriteFile(tree+"/new", nil, 0o600)
	expect(t, 1, "has uncommitted changes", append(remove, tree)...)
	os.Remove(tree + "/new")
	expect(t, 1, "is not under worktree_root", append(remove, repo)...)
	expect(t, 0, `{"status": "removed", "path": "`+tree+`", "branch": "c/one"}`, append(remove, tree)...)
}

func TestPrepareDir(t *testing.T) {
	root, dir := setupDir(t)
	argv := []string{"prepare-dir", "--claude-md", filepath.Join(dir, "CLAUDE.md")}
	expect(t, 0, "created: "+root+"/work/T-0001-a\n", append(argv, "--work", "T-0001-a")...)
	expect(t, 0, "exists: "+root+"/work/T-0001-a\n", append(argv, "--work", "T-0001-a")...)
	expect(t, 1, "must match T-<number>-<slug>", append(argv, "--work", "../T-0001-a")...)
	expect(t, 0, "created: "+root+"/work/P-0001-a/.claude/settings.json", append(argv, "--project", "P-0001-a")...)
	os.Symlink(dir, root+"/work/T-0002-x")
	expect(t, 1, "resolves outside", append(argv, "--work", "T-0002-x")...)
	expect(t, 1, "must be https://<host>/<owner>/<repo>", append(argv, "--clone", "file:///etc")...)

	saved := Run
	defer func() { Run = saved }()
	Run = func(c Command) (Result, error) {
		if c.Argv[1] == "clone" {
			os.MkdirAll(c.Argv[len(c.Argv)-1], 0o755)
			return Result{}, ErrTimeout
		}
		return Result{Code: 1}, nil
	}
	expect(t, 1, "git clone timed out after 300 seconds", append(argv, "--clone", "https://example.invalid/o/r")...)
	if py.Exists(root + "/src/example.invalid/o/r") {
		t.Error("a failed clone stays")
	}
}

func TestChat(t *testing.T) {
	_, dir := setupDir(t)
	state := filepath.Join(dir, "state.json")
	saved := Run
	defer func() { Run = saved }()
	var sent []string
	Run = func(c Command) (Result, error) { sent = append(sent, strings.Join(c.Argv, " ")); return Result{}, nil }
	expect(t, 0, `{"id": "C-0001", "notified": true}`, "chat-send", "--state", state, "--text", "質問")
	os.WriteFile(filepath.Join(dir, chatInbox, "C-0010.json"), []byte("["), 0o600)
	expect(t, 0, `"C-0011"`, "chat-send", "--state", state, "--text", "x")
	if want := []string{"hc send sv chat: C-0001", "hc send sv chat: C-0011"}; !slices.Equal(sent, want) {
		t.Errorf("sent %q", sent)
	}
	expect(t, 1, "the text is empty", "chat-send", "--state", state, "--text", " \n")
	expect(t, 0, `"warnings": ["C-0010.json: `, "chat-inbox", "--state", state)
	expect(t, 0, `{"id": "C-0001", "reply": null, "replied_at": null}`, "chat-wait", "--state", state, "--id", "C-0001", "--timeout", "0")
	expect(t, 0, `{"id": "C-0001", "replied_at": "`, "chat-reply", "--state", state, "--id", "C-0001", "--text", "答え")
	expect(t, 1, "was already answered at", "chat-reply", "--state", state, "--id", "C-0001", "--text", "y")
	expect(t, 0, `"reply": "答え"`, "chat-wait", "--state", state, "--id", "C-0001")
	expect(t, 1, "is not a chat request id", "chat-wait", "--state", state, "--id", "../x")
}

func TestAdvisorBrief(t *testing.T) {
	root, dir := setupDir(t)
	out := expect(t, 0, "started by `svctl session` in `"+root+"/bin`", "advisor-brief", "--dir", dir)
	if strings.ContainsAny(out, "{}‵") {
		t.Error("a field or a stand-in is left in the brief")
	}
	os.WriteFile(filepath.Join(dir, "CLAUDE.md"), []byte("## Locations\n- advisor: "+dir+"/chat\n"), 0o600)
	expect(t, 1, "must lie outside the supervisor directory", "advisor-brief", "--dir", dir)
}

func TestCheckTemplate(t *testing.T) {
	file := filepath.Join(t.TempDir(), "t.md")
	head := "---\ntags:\n  - supervised\nstatus: backlog\nassignee: user\nsummary:\n---\n"
	for _, c := range []struct{ text, want string }{
		{head + "## 概要\n\n## ログ\n", "ok: task template"},
		{head + "## ログ\n\n## 概要\n", "sections must follow the order ['概要', 'ログ']; got ['ログ', '概要']"},
		{strings.Replace(head, "supervised", "task", 1) + "## 概要\n", "missing ['supervised']"},
		{strings.Replace(head, "backlog", "done", 1) + "## 概要\n", "status must be backlog, got 'done'"},
		{strings.Replace(head, "summary:\n", "", 1) + "x\n", "the body must have a '## 概要' section"},
	} {
		os.WriteFile(file, []byte(c.text), 0o600)
		code := 1
		if strings.HasPrefix(c.want, "ok") {
			code = 0
		}
		expect(t, code, c.want, "check-template", "--kind", "task", "--file", file)
	}
}

// A new binary replaces the installed one only when its version and its guard work.
func TestSetupInstallsOnlyAWorkingBinary(t *testing.T) {
	root, dir := setupDir(t)
	skill, _ := filepath.Abs("../../..")
	installed, self := filepath.Join(dir, ".supervisor/svctl"), filepath.Join(root, "new")
	saved := Self
	Self = self
	defer func() { Self = saved }()
	script := func(version, guard string) string {
		return "#!/bin/sh\nif [ \"$1\" = version ]; then echo " + version + "; exit; fi\n" + guard + "\n"
	}
	const works = `case $(/bin/cat) in *push*) exit 3;; esac; exit 10`
	for _, c := range []struct{ text, want string }{
		{script(SourceHash, works), "created: " + installed},
		{script(SourceHash, works), "exists: " + installed},
		{script("other", works), `version printed "other"`},
		{script(SourceHash, "exit 10"), "its guard ended with 0 instead of 2 for `git push`"},
		{script(SourceHash, "exit 0"), "its guard ended with 2 instead of 0 for `git log`"},
		{script(SourceHash, "exit 3"), "its guard ended with 2 instead of 0 for `git log`"},
		{script(SourceHash, "# new\n"+works), "updated: " + installed},
	} {
		before, _ := os.ReadFile(installed)
		os.WriteFile(self, []byte(c.text), 0o600)
		code, out := cli(t, "setup", "--dir", dir, "--skill", skill)
		after, _ := os.ReadFile(installed)
		if !strings.Contains(out, c.want) {
			t.Errorf("%s: got %d %s", c.want, code, out)
		}
		if changed := string(after) != string(before); (code != 0 && changed) || (code == 0 && string(after) != c.text) {
			t.Errorf("%s: exit code %d, changed %v", c.want, code, changed)
		}
	}
	if left, _ := filepath.Glob(filepath.Join(dir, ".supervisor/.*")); len(left) != 0 {
		t.Errorf("left behind: %q", left)
	}
}

func TestInstallHooksReplacesOnlyTheEarlierCommand(t *testing.T) {
	path := filepath.Join(t.TempDir(), "settings.json")
	wanted := []hook{{"PreToolUse", "m", "new", "old"}}
	for _, c := range []struct{ entries, want, status string }{
		{`[]`, `[{"matcher": "m", "hooks": [{"type": "command", "command": "new"}]}]`, "updated"},
		{`[{"matcher": "x", "hooks": [{"command": "mine"}, {"command": "old", "timeout": 5}]}, {"hooks": []}, {"matcher": "y"}]`,
			`[{"matcher": "x", "hooks": [{"command": "mine"}, {"command": "new", "timeout": 5}]}, {"hooks": []}, {"matcher": "y"}]`, "updated"},
		{`[{"hooks": [{"command": "old"}]}, {"hooks": [{"command": "mine"}, {"command": "old"}]}, {"hooks": [{"command": "new"}]}]`,
			`[{"hooks": [{"command": "mine"}]}, {"hooks": [{"command": "new"}]}]`, "updated"},
		{`[{"hooks": [{"command": "old "}, {"command": "new"}]}]`, `[{"hooks": [{"command": "old "}, {"command": "new"}]}]`, "exists"},
	} {
		os.WriteFile(path, []byte(`{"hooks": {"PreToolUse": `+c.entries+`}}`), 0o600)
		settings, err := readSettings(path, []string{"PreToolUse"}, "setup")
		if err != nil {
			t.Fatal(err)
		}
		status, err := installHooks(path, settings, wanted, py.NewObject())
		if got := py.Encode(settings.O("hooks").V("PreToolUse"), py.Default); err != nil || status != c.status || got != c.want {
			t.Errorf("%s: %s, %v\n got %s\nwant %s", c.entries, status, err, got, c.want)
		}
	}
}
