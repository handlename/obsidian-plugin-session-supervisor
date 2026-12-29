package supervisor

import (
	"slices"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// objects is the objects of a list, as the loops over the tasks or workers of a valid state need them.
func objects(list []any) []*Obj {
	out := make([]*Obj, 0, len(list))
	for _, item := range list {
		out = append(out, py.Dict(item))
	}
	return out
}

// sortedKeys is sorted() of a set of strings.
func sortedKeys(set map[string]bool) []string {
	out := make([]string, 0, len(set))
	for s := range set {
		out = append(out, s)
	}
	slices.Sort(out)
	return out
}
