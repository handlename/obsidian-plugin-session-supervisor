package py

import (
	"os"
	"path/filepath"
	"slices"
	"testing"
)

func TestJSON(t *testing.T) {
	state := Format{Item: ", ", Key: ": ", Indent: 2, Sort: true}
	for _, c := range []struct {
		in     string
		format Format
		want   string
	}{
		{`{"b":1.50,"a":[1e16,12345678901234567890,-0.0,true,null]}`, Default, `{"b": 1.5, "a": [1e+16, 12345678901234567890, -0.0, true, null]}`},
		{`"あ\ud83d\ude00\ud800<&>\u007f"`, Default, `"\u3042\ud83d\ude00\ud800<&>\u007f"`},
		{`{"b":{},"a":["あ",[]]}`, state, "{\n  \"a\": [\n    \"あ\",\n    []\n  ],\n  \"b\": {}\n}"},
		{`{"a":1,"b":2,"a":3}`, Default, `{"a": 3, "b": 2}`},
	} {
		v, err := Decode(c.in)
		if err != nil {
			t.Errorf("%s: %v", c.in, err)
		} else if got := Encode(v, c.format); got != c.want {
			t.Errorf("%s: got %s, want %s", c.in, got, c.want)
		}
	}
	for _, bad := range []string{"", "{", `{"a":1,}`, "01", "1 2", "\"a\tb\"", `"\x"`, "tru"} {
		if v, err := Decode(bad); err == nil {
			t.Errorf("%q decodes to %v", bad, v)
		}
	}
}

func TestShell(t *testing.T) {
	for in, want := range map[string][]string{
		`git commit -m 'a b' && x`: {"git", "commit", "-m", "a b", "&&", "x"},
		`a"b c"d\ e;(f)>g`:         {"ab cd e", ";(", "f", ")>", "g"},
		`x "" # y`:                 {"x", "", "#", "y"},
	} {
		if got, err := ShellTokens(in); err != nil || !slices.Equal(got, want) {
			t.Errorf("%s: %q, %v; want %q", in, got, err, want)
		}
	}
	if _, err := ShellTokens("a 'b"); err == nil {
		t.Error("an open quote is no error")
	}
	for in, want := range map[string]string{"": "''", "a/b-1": "a/b-1", "a b": "'a b'", "it's": `'it'"'"'s'`, "日": "'日'"} {
		if got := Quote(in); got != want {
			t.Errorf("%q: %s, want %s", in, got, want)
		}
	}
}

func TestText(t *testing.T) {
	if got := SplitLines("a\r\nb\u2028c\x1cd\n"); !slices.Equal(got, []string{"a", "b", "c", "d"}) {
		t.Errorf("SplitLines: %q", got)
	}
	if got := Strip("\u3000\x1f a \u00a0"); got != "a" {
		t.Errorf("Strip: %q", got)
	}
	if got := Repr("it's\n\u200b"); got != `"it's\n\u200b"` {
		t.Errorf("Repr: %s", got)
	}
}

func TestPaths(t *testing.T) {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	t.Setenv("HOME", root)
	if err := os.Mkdir(root+"/real", 0o755); err != nil {
		t.Fatal(err)
	}
	for link, target := range map[string]string{"link": "real", "loop": "loop", "up": "real/.."} {
		if err := os.Symlink(target, root+"/"+link); err != nil {
			t.Fatal(err)
		}
	}
	for in, want := range map[string]string{
		"/link/missing/x": "/real/missing/x", "/link/../link": "/real", "/up/link/a": "/real/a", "/loop/x": "/loop/x", "/missing/../real": "/real",
	} {
		if got := RealPath(root + in); got != root+want {
			t.Errorf("RealPath %s: %s, want %s", in, got, root+want)
		}
	}
	for in, want := range map[string]string{"//a/../b/.": "//b", "///a": "/a", "": ".", "../a/..": ".."} {
		if got := NormPath(in); got != want {
			t.Errorf("NormPath %q: %q, want %q", in, got, want)
		}
	}
	if got := ExpandUser("~/x"); got != root+"/x" {
		t.Errorf("ExpandUser: %s", got)
	}
}
