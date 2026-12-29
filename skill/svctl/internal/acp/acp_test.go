package acp

import (
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestWithCwd(t *testing.T) {
	for _, c := range []struct{ line, want string }{
		{`{"method":"session/new","params":{"cwd":"/vault","n":1.50}}` + "\n", `{"method": "session/new", "params": {"cwd": "/chat", "n": 1.5}}` + "\n"},
		{`{"method":"session/prompt","params":{"text":"\"cwd\": あ"}}` + "\n", ""},
		{`{"id":2,"result":{"cwd":"/vault"}}` + "\n", ""},
		{`{"method":"x","params":["cwd"]}` + "\n", ""},
		{`{"cwd"`, ""},
		{"x\n", ""},
		{"\uFEFF" + `{"method":"m","params":{"cwd":"/v"}}`, `{"method": "m", "params": {"cwd": "/chat"}}` + "\n"},
	} {
		if c.want == "" {
			c.want = c.line
		}
		if got := string(WithCwd([]byte(c.line), "/chat")); got != c.want {
			t.Errorf("%s: got %s, want %s", c.line, got, c.want)
		}
	}
}

func TestRun(t *testing.T) {
	dir, _ := filepath.EvalSymlinks(t.TempDir())
	stdin := `{"method":"session/new","params":{"cwd":"/vault"}}` + "\nlast line without a newline"
	if code := Run([]string{dir, "sh", "-c", "pwd > out; cat >> out"}, strings.NewReader(stdin)); code != 0 {
		t.Fatalf("exit code %d", code)
	}
	want := dir + "\n" + `{"method": "session/new", "params": {"cwd": "` + dir + `"}}` + "\nlast line without a newline"
	if got, _ := os.ReadFile(dir + "/out"); string(got) != want {
		t.Errorf("got %q, want %q", got, want)
	}

	open, writer := io.Pipe() // stdin that never ends
	defer writer.Close()
	for _, c := range []struct {
		argv []string
		want int
	}{
		{[]string{dir, "sh", "-c", "exit 3"}, 3},
		{[]string{dir, "sh", "-c", "kill -TERM $$"}, 143},
		{[]string{dir, "no-such-agent-command"}, 127},
		{[]string{dir, "/no/such/agent"}, 127},
		{[]string{dir + "/missing", "sh"}, 2},
		{[]string{dir}, 2},
	} {
		if got := Run(c.argv, open); got != c.want {
			t.Errorf("%v: exit code %d, want %d", c.argv, got, c.want)
		}
	}
}
