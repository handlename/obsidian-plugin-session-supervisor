package supervisor

import (
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	prStatusFields = []string{"state", "review", "ci"}
	prStatusValues = map[string][]string{
		"state":  {"draft", "open", "merged", "closed"},
		"review": {"approved", "changes_requested", "review_required", "none"},
		"ci":     {"success", "failure", "pending", "none"},
	}
)

// getOr is o.get(key, other).
func getOr(o *Obj, key string, other any) any {
	if o.Has(key) {
		return o.V(key)
	}
	return other
}

// strOf is a value that Python calls a method of str on.
func strOf(v any) string {
	s, ok := v.(string)
	if !ok {
		py.Raise("AttributeError", "'%s' object is no str", py.TypeName(v))
	}
	return s
}

// textOf is `v or ""` as a string.
func textOf(v any) string { return strOf(py.Or(v, "")) }

// intOf is a value that Python compares with an integer.
func intOf(v any) int {
	n, ok := py.ToInt(v)
	if !ok {
		py.Raise("TypeError", "'>' not supported between instances of 'int' and '%s'", py.TypeName(v))
	}
	return n
}

func blank(line string) bool { return py.Strip(line) == "" }
