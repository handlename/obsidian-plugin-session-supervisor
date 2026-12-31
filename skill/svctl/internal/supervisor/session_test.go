package supervisor

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// sessionDir is a supervisor directory whose hc and herdr-app are fakes that log their arguments, the only programs on PATH.
func sessionDir(t *testing.T, locations, hc string) (dir string, calls func() []string) {
	t.Helper()
	dir = t.TempDir()
	log := filepath.Join(dir, "calls.log")
	write(t, filepath.Join(dir, "CLAUDE.md"), "## Locations\n"+locations)
	write(t, filepath.Join(dir, "state.json"), storedState)
	write(t, filepath.Join(dir, ".supervisor/core-rules.md"), "RULES\n\n")
	fakePrograms(t, map[string]string{
		"hc":        `echo "hc $*" >> '` + log + "'\n" + hc,
		"herdr-app": `echo "herdr-app $*" >> '` + log + "'\necho '{\"spaces\": []}'\n",
	})
	t.Setenv("HOME", dir)
	saved := Sleep
	Sleep = func(time.Duration) {}
	t.Cleanup(func() { Sleep = saved })
	return dir, func() []string {
		data, _ := os.ReadFile(log)
		return strings.Split(strings.TrimSpace(string(data)), "\n")
	}
}

const (
	nothingRuns = `case "$1 $3" in "get --json") echo '{"address": "t9", "state": "live"}' ;; get*) exit 1 ;; "ls "*) echo '{"terminals": []}' ;; esac`
	svRuns      = `case "$1 $2" in "get x-sv") exit 0 ;; get*) exit 1 ;; esac`
)

// A child that outlives the program, such as the ssh of git, does not hold up the timeout.
func TestTimeoutEndsTheWait(t *testing.T) {
	start := time.Now()
	_, err := runCommand(Command{Argv: []string{"/bin/sh", "-c", "/bin/sleep 8 & wait"}, Timeout: 100 * time.Millisecond})
	if err != ErrTimeout || time.Since(start) > 5*time.Second {
		t.Errorf("%v after %v", err, time.Since(start))
	}
}

func TestSessionStart(t *testing.T) {
	dir, calls := sessionDir(t, "- name_prefix: x-\n", nothingRuns)
	if code, out := cli(t, "session", "start", "--dir", dir); code != 0 {
		t.Fatalf("%d %s", code, out)
	}
	got := calls()
	at := func(part string) int {
		return slices.IndexFunc(got, func(call string) bool { return strings.Contains(call, part) })
	}
	order := []int{at("rm x-sv-watch"), at("--name x-sv --cwd"), at(Self + " watch-vault --state state.json --notify x-sv"),
		at("terminal.keep"), at("--name x-sv-chat --cwd " + dir + "/chat")}
	if !slices.IsSorted(order) || order[0] < 0 {
		t.Errorf("order %v of %q", order, got)
	}
	if !strings.Contains(got[order[1]], " claude --append-system-prompt RULES --model opus ") {
		t.Errorf("sv lacks its core rules: %q", got[order[1]])
	}
}

func TestSessionRefuses(t *testing.T) {
	for _, c := range []struct {
		name, action, locations, hc, want string
		calls                             []string
	}{
		{"a running sv", "start", "- name_prefix: x-\n", svRuns, "x-sv exists; use restart", []string{"hc get x-sv"}},
		{"an invalid name_prefix", "restart", "- name_prefix: X/\n", "", "name_prefix", []string{""}},
		{"no advisor", "advisor", "", "", "no advisor", []string{""}},
	} {
		t.Run(c.name, func(t *testing.T) {
			dir, calls := sessionDir(t, c.locations, c.hc)
			code, out := cli(t, "session", c.action, "--dir", dir)
			if code != 1 || !strings.Contains(out, c.want) || !slices.Equal(calls(), c.calls) {
				t.Errorf("%d %q, calls %q", code, out, calls())
			}
		})
	}
}

func TestSessionDirectoryAndUsage(t *testing.T) {
	dir, calls := sessionDir(t, "- name_prefix: x-\n", nothingRuns)
	installed := filepath.Join(dir, ".supervisor/svctl")
	write(t, installed, "")
	link := filepath.Join(t.TempDir(), "sv")
	if err := os.Symlink(installed, link); err != nil {
		t.Fatal(err)
	}
	saved := Self
	defer func() { Self = saved }()
	for _, Self = range []string{installed, link} {
		if code, out := cli(t, "session", "stop"); code != 0 || !slices.Contains(calls(), "hc kill x-sv") {
			t.Errorf("%s: %d %s", Self, code, out)
		}
		os.Remove(filepath.Join(dir, "calls.log"))
	}
	Self = filepath.Join(dir, "svctl")
	if code, out := cli(t, "session", "stop"); code != 1 || !strings.Contains(out, "--dir") {
		t.Errorf("outside a supervisor directory: %d %s", code, out)
	}
	for _, argv := range [][]string{{"session"}, {"session", "nonesuch"}, {"session", "--help"}, {"session", "stop", "x"}} {
		if code, out := cli(t, argv...); code != 2 || !strings.HasPrefix(out, "usage: svctl session start|restart|stop|chat|advisor ") {
			t.Errorf("%q: %d %s", argv, code, out)
		}
	}
	if calls()[0] != "" {
		t.Errorf("a refused call ran %q", calls())
	}
}
