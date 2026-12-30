package main

import (
	"bytes"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func build(t *testing.T, args ...string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "svctl")
	if out, err := exec.Command("go", append([]string{"build", "-o", path}, args...)...).CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	return path
}

func runCommand(t *testing.T, cmd *exec.Cmd, stdin string) (code int, stdout, stderr string) {
	t.Helper()
	var out, errOut bytes.Buffer
	cmd.Stdin, cmd.Stdout, cmd.Stderr = strings.NewReader(stdin), &out, &errOut
	var exit *exec.ExitError
	if err := cmd.Run(); err != nil && !errors.As(err, &exit) {
		t.Fatal(err)
	}
	return cmd.ProcessState.ExitCode(), out.String(), errOut.String()
}

const (
	push   = `{"tool_name":"Bash","tool_input":{"command":"git push"}}`
	status = `{"tool_name":"Bash","tool_input":{"command":"git status"}}`
)

func TestCommandLine(t *testing.T) {
	svctl, dir := build(t, "-ldflags", "-X main.sourceHash=0123456789ab", "."), t.TempDir()
	for _, c := range []struct {
		argv           string
		stdin          string
		code           int
		stdout, stderr string
	}{
		{"version", "", 0, "0123456789ab\n", ""},
		{"guard --dir " + dir, push, 3, "", "[session-supervisor guard] blocked: git push"},
		{"guard --dir " + dir, status, 0, "", ""},
		{"guard --dir " + dir, "{not json", 3, "", "[session-supervisor guard] blocked: this call could not be checked: "},
		{"guard --dir " + dir, "[]", 3, "", "[session-supervisor guard] blocked: this call could not be checked: the payload is not an object"},
		{"guard --hook --dir " + dir, push, 3, "", "[session-supervisor guard] blocked: git push"},
		{"guard --hook --dir " + dir, status, 10, "", ""},
		{"guard --hook --dir " + dir, "", 3, "", "could not be checked"},
		{"guard --dir " + dir + " --role worker", push, 2, "", "invalid choice"},
		{"guard", push, 2, "", "required: --dir"},
		{"acp", "", 2, "", "usage: svctl acp"},
		{"nonesuch", "", 2, "", "invalid choice: 'nonesuch'"},
		{"digest", "", 2, "", "required: --state"},
		{"", "", 2, "", "a command is required"},
	} {
		code, stdout, stderr := runCommand(t, exec.Command(svctl, strings.Fields(c.argv)...), c.stdin)
		if code != c.code || stdout != c.stdout || !strings.Contains(stderr, c.stderr) || (c.stderr == "") != (stderr == "") {
			t.Errorf("svctl %s: %d, %q, %q", c.argv, code, stdout, stderr)
		}
	}
	target := filepath.Join(dir, "new")
	if code, _, stderr := runCommand(t, exec.Command(svctl, "setup", "--dir", target), ""); code != 1 || !strings.Contains(stderr, "run setup with scripts/setup.sh") {
		t.Errorf("setup: %d, %q", code, stderr)
	}
	if _, err := os.Stat(target); err == nil {
		t.Error("setup without a skill folder wrote something")
	}
}

// The hook lets a call through on 10 alone (skill/tests/test_switch.py runs it).
func TestCrashingGuard(t *testing.T) {
	crashing, dir := build(t, "-tags", "guardcrash", "."), t.TempDir()
	guard := func() *exec.Cmd { return exec.Command(crashing, "guard", "--hook", "--dir", dir) }
	if code, _, stderr := runCommand(t, guard(), status); code != 3 || !strings.Contains(stderr, "could not be checked: crash in the guard") {
		t.Errorf("a recovered panic: %d, %q", code, stderr)
	}
	t.Setenv("SVCTL_CRASH", "fatal")
	if code, _, stderr := runCommand(t, guard(), status); code != 2 || !strings.Contains(stderr, "panic: crash outside") {
		t.Errorf("a fatal panic: %d, %q", code, stderr)
	}
}

func TestUnreadableClaudeMD(t *testing.T) {
	svctl, dir := build(t, "."), t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "CLAUDE.md"), []byte("## Locations\n\xff\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	want := "CLAUDE.md is not UTF-8. The user has to repair " + filepath.Join(dir, "CLAUDE.md")
	write := `{"tool_name":"Write","tool_input":{"file_path":"` + dir + `/x"},"cwd":"` + dir + `"}`
	for _, c := range []struct {
		role, stdin string
		code        int
	}{{"", status, 3}, {"", write, 3}, {"chat", write, 3}, {"manager", write, 3}, {"chat", status, 10}, {"manager", status, 10}} {
		argv := []string{"guard", "--hook", "--dir", dir}
		if c.role != "" {
			argv = append(argv, "--role", c.role)
		}
		if code, _, stderr := runCommand(t, exec.Command(svctl, argv...), c.stdin); code != c.code || (code == 3) != strings.Contains(stderr, want) {
			t.Errorf("%v: %d, %q", c, code, stderr)
		}
	}
}
