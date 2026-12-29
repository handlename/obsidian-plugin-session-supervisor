package guard

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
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

func payload(tool, key, value string) *py.Object {
	input, call := py.NewObject(), py.NewObject()
	input.Set(key, value)
	call.Set("tool_name", tool)
	call.Set("tool_input", input)
	return call
}

func noEnv(string) string { return "" }

func decide(t *testing.T, call any, dir string, getenv func(string) string, role string) string {
	t.Helper()
	message, err := Decide(call, dir, getenv, role)
	if err != nil {
		t.Fatal(err)
	}
	return message
}

// The Python version writes the fixture (test_guard_verdict_fixture).
func TestBashVerdicts(t *testing.T) {
	text, err := os.ReadFile("../../../tests/fixtures/guard_bash.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Command, Role, Message string
		NamePrefix             string `json:"name_prefix"`
	}
	if err := json.Unmarshal(text, &cases); err != nil {
		t.Fatal(err)
	}
	blocked := 0
	for _, c := range cases {
		dir := t.TempDir()
		if c.NamePrefix != "" {
			write(t, dir+"/CLAUDE.md", "## Locations\n- name_prefix: "+c.NamePrefix+"\n")
		}
		if got := decide(t, payload("Bash", "command", c.Command), dir, noEnv, c.Role); got != c.Message {
			t.Errorf("role %q, prefix %q: %q\n got %q\nwant %q", c.Role, c.NamePrefix, c.Command, got, c.Message)
		}
		if c.Message != "" {
			blocked++
		}
	}
	if blocked < 50 || len(cases)-blocked < 50 {
		t.Errorf("%d of %d cases are blocked", blocked, len(cases))
	}
}

// The scan for tool names must stay linear: with a quadratic one this took more than half a minute.
func TestLongCommandIsJudgedInTime(t *testing.T) {
	start := time.Now()
	got := decide(t, payload("Bash", "command", "git push; echo '"+strings.Repeat("hc ", 100000)+"' `git x`"), t.TempDir(), noEnv, "")
	if !strings.Contains(got, "git push") {
		t.Errorf("not blocked: %q", got)
	}
	if took := time.Since(start); took > 5*time.Second {
		t.Errorf("took %s", took)
	}
}

func TestPaths(t *testing.T) {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	t.Setenv("HOME", root+"/home")
	sup, vault, reference := root+"/sup", root+"/vault", root+"/ref/work.md"
	write(t, reference, "")
	write(t, root+"/out/x.txt", "")
	write(t, sup+"/CLAUDE.md", "")
	for link, target := range map[string]string{sup + "/link": root + "/out", root + "/link.md": reference} {
		if err := os.Symlink(target, link); err != nil {
			t.Fatal(err)
		}
	}
	const outside, setup, notes, config = "outside the supervisor directory", "written only by setup or commit", "vault notes are written only", "configuration directory"
	shared := "## Locations\n- vault: " + vault + "\n- root: sv1\n- reference: " + reference + "\n"
	for _, c := range []struct{ locations, path, role, want string }{
		{"", root + "/out/x.txt", "", outside},
		{"", "../x", "", outside},
		{"", sup + "/link/x.txt", "", outside},
		{"", sup + "/.claude/settings.json", "", setup},
		{"", sup + "/state.json", "", setup},
		{"", sup + "/sv.sh", "", setup},
		{"", sup + "/.supervisor/state_tool.py", "", setup},
		{"", sup + "/.supervisor/svctl", "", setup},
		{"", sup + "/.supervisor/core-rules.md", "", setup},
		{"", sup + "/vault/2026/x.md", "", notes},
		{"", "~/.claude/settings.json", "", config},
		{"", "~/.claude/projects/x/memory/m.md", "", ""},
		{"", "~/.claude/projects/x/memory", "", config},
		{"", sup + "/state.next.json", "", ""},
		{"", "state.next.json", "", ""},
		{"", root + "/scratch/n.txt", "", ""},
		{shared, vault + "/sv1/2026/x.md", "", notes},
		{shared, vault + "/CLAUDE.md", "", outside},
		{shared, reference, "", ""},
		{shared, root + "/link.md", "", ""},
		{shared, reference, Manager, outside},
		{shared, reference, Chat, outside},
		{shared, root + "/ref/other.md", "", outside},
		{shared + "- cache: /x\n", reference, "", outside},
	} {
		write(t, sup+"/CLAUDE.md", c.locations)
		got, err := PathViolation(c.path, sup, sup, "~/.claude", []string{root + "/scratch"}, c.role == "")
		if err != nil || !strings.Contains(got, c.want) || (c.want == "") != (got == "") {
			t.Errorf("%s (role %q): got %q, %v; want %q", c.path, c.role, got, err, c.want)
		}
	}
}

func TestDecideRoutesTools(t *testing.T) {
	dir := t.TempDir()
	for tool, key := range map[string]string{"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"} {
		if got := decide(t, payload(tool, key, "/nonexistent/x"), dir, noEnv, ""); !strings.Contains(got, "blocked: "+tool+" /nonexistent/x (outside") {
			t.Errorf("%s: %q", tool, got)
		}
	}
	numberAsCwd := payload("Write", "file_path", "/nonexistent/x")
	numberAsCwd.Set("cwd", 0.0)
	if got := decide(t, numberAsCwd, dir, noEnv, ""); got == "" {
		t.Error("a cwd that is no string lets the call through")
	}
	noInput := py.NewObject()
	noInput.Set("tool_name", "Bash")
	textInput := py.NewObject()
	textInput.Set("tool_name", "Edit")
	textInput.Set("tool_input", "x")
	for name, call := range map[string]any{"another tool": payload("Read", "file_path", "/etc/hosts"), "no input": noInput, "text as input": textInput} {
		if got := decide(t, call, dir, noEnv, ""); got != "" {
			t.Errorf("%s: %q", name, got)
		}
	}
	getenv := func(key string) string { return map[string]string{"CLAUDE_CONFIG_DIR": "/conf"}[key] }
	if got := decide(t, payload("Write", "file_path", "/conf/projects/x/memory/m.md"), dir, getenv, ""); got != "" {
		t.Errorf("CLAUDE_CONFIG_DIR is not used: %q", got)
	}
	if _, err := Decide([]any{}, dir, noEnv, ""); err == nil {
		t.Error("a payload that is no object is no error")
	}
}
