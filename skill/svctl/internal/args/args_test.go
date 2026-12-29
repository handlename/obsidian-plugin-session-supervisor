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
		values, err := ParseOptions(strings.Fields(c.argv), options)
		if c.problem != "" {
			if err == nil || !strings.Contains(err.Error(), c.problem) {
				t.Errorf("%s: %v, want %q", c.argv, err, c.problem)
			}
		} else if err != nil || values.S("dir") != c.dir || values.S("role") != c.role {
			t.Errorf("%s: %v, %v", c.argv, values, err)
		}
	}
}

func TestKinds(t *testing.T) {
	options := []Option{{Name: "--text", Group: "g", Required: true}, {Name: "--file", Group: "g", Required: true}, {Name: "--n", Kind: Number, Default: 1},
		{Name: "--full", Kind: Flag}, {Name: "--run", Kind: Append}, {Name: "--closed", Kind: AppendLists}, {Name: "message", Kind: Positional, Required: true}}
	values, err := ParseOptions([]string{"--closed", "a", "b", "--closed", "--run", "x", "--run=y", "hello", "--text=- a b", "--full"}, options)
	if err != nil || values.S("message") != "hello" || values.S("text") != "- a b" || values.Int("n") != 1 || !values.Flag("full") ||
		strings.Join(values.List("run"), ",") != "x,y" || len(values.Lists("closed")) != 2 || len(values.Lists("closed")[0]) != 2 {
		t.Errorf("%v, %v", values, err)
	}
	for argv, problem := range map[string]string{
		"m":                      "one of the arguments --text --file is required",
		"m --text a --file b":    "not allowed with",
		"--text a":               "required: message",
		"m --text a --n x":       "invalid int value",
		"m --text a --full=true": "ignored explicit argument",
	} {
		if _, err := ParseOptions(strings.Fields(argv), options); err == nil || !strings.Contains(err.Error(), problem) {
			t.Errorf("%s: %v, want %q", argv, err, problem)
		}
	}
}
