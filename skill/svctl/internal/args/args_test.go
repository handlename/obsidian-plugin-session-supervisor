package args

import (
	"strings"
	"testing"
)

func TestParse(t *testing.T) {
	options := []Option{{Name: "--dir", Required: true}, {Name: "--role", Choices: []string{"manager", "chat"}}, {Name: "--root"}}
	for _, c := range []struct{ argv, dir, role, problem string }{
		{"--dir /a --role chat", "/a", "chat", ""},
		{"--dir=/a=b", "/a=b", "", ""},
		{"--d /a --rol=chat", "/a", "chat", ""},
		{"--dir -1", "-1", "", ""},
		{"--dir -", "-", "", ""},
		{"--role chat", "", "", "required: --dir"},
		{"--dir", "", "", "expected one argument"},
		{"--dir --role chat", "", "", "expected one argument"},
		{"--dir /a --role worker", "", "", "invalid choice"},
		{"--dir /a --ro x", "", "", "ambiguous"},
		{"--dir /a --other x", "", "", "unrecognized"},
		{"--dir /a x", "", "", "unrecognized"},
	} {
		values, err := Parse(strings.Fields(c.argv), options)
		if c.problem != "" {
			if err == nil || !strings.Contains(err.Error(), c.problem) {
				t.Errorf("%s: %v, want %q", c.argv, err, c.problem)
			}
		} else if err != nil || values["dir"] != c.dir || values["role"] != c.role {
			t.Errorf("%s: %v, %v", c.argv, values, err)
		}
	}
}
