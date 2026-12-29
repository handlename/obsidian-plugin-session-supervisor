package main

import (
	"bytes"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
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

// hook is the command that setup installs, with svctl in the place of `python3 state_tool.py`: only a block of the
// guard may stop a tool call.
func hook(svctl, dir string) *exec.Cmd {
	return exec.Command("sh", "-c", py.Quote(svctl)+" guard --dir "+py.Quote(dir)+"; [ $? -eq 3 ] && exit 2; exit 0")
}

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
		{"guard --dir " + dir, "{not json", 0, "", "[session-supervisor guard] warning:"},
		{"guard --dir " + dir, "[]", 0, "", "[session-supervisor guard] warning:"},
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
	if code, _, _ := runCommand(t, hook(svctl, dir), push); code != 2 {
		t.Errorf("the hook lets git push through: exit code %d", code)
	}
	if code, _, _ := runCommand(t, hook(svctl, dir), status); code != 0 {
		t.Errorf("the hook blocks git status: exit code %d", code)
	}
}

// A guard that cannot judge lets the call through, as the Python version does.
func TestBrokenGuardDoesNotBlock(t *testing.T) {
	crashing, dir := build(t, "-tags", "guardcrash", "."), t.TempDir()
	if code, _, stderr := runCommand(t, exec.Command(crashing, "guard", "--dir", dir), push); code != 0 || !strings.Contains(stderr, "warning: crash in the guard") {
		t.Errorf("a recovered panic: %d, %q", code, stderr)
	}
	t.Run("fatal", func(t *testing.T) {
		t.Setenv("SVCTL_CRASH", "fatal")
		if code, _, stderr := runCommand(t, exec.Command(crashing, "guard", "--dir", dir), push); code != 2 || !strings.Contains(stderr, "panic: crash outside") {
			t.Errorf("a fatal panic: %d, %q", code, stderr)
		}
		if code, _, _ := runCommand(t, hook(crashing, dir), push); code != 0 {
			t.Errorf("the hook of a crashed guard exits with %d", code)
		}
	})
	notExecutable := filepath.Join(dir, "svctl")
	if err := os.WriteFile(notExecutable, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{notExecutable, dir + "/missing"} {
		if code, _, _ := runCommand(t, hook(path, dir), push); code != 0 {
			t.Errorf("the hook of %s exits with %d", path, code)
		}
	}
}
