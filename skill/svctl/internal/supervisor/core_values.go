package supervisor

import (
	"math"
	"strconv"
	"strings"
	"unicode"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// listAt is what `for x in o.get(key, [])` goes over.
func listAt(o *Obj, key string) []any {
	if !o.Has(key) {
		return nil
	}
	return py.Items(o.V(key))
}

func objectsAt(o *Obj, key string) []*Obj { return objects(listAt(o, key)) }

func truthyAt(o *Obj, key string) bool { return py.Truthy(o.V(key)) }

// orEmpty is `v or {}` where Python calls a method of dict on it.
func orEmpty(v any) *Obj {
	if !py.Truthy(v) {
		return py.NewObject()
	}
	return py.Dict(v)
}

// requireHashable raises where Python looks for v in a dict or set.
func requireHashable(v any) {
	switch v.(type) {
	case []any, *Obj:
		py.Raise("TypeError", "unhashable type: '%s'", py.TypeName(v))
	}
}

// find is the object of an index by id, nil (which reads as empty) without one.
func find(index *Obj, id any) *Obj {
	requireHashable(id)
	key, ok := id.(string)
	if !ok {
		return nil
	}
	return index.O(key)
}

// byID is {o.get("id"): o for o in list}.
func byID(list []*Obj) *Obj {
	out := py.NewObject()
	for _, o := range list {
		requireHashable(o.V("id"))
		if id, ok := o.V("id").(string); ok {
			out.Set(id, o)
		}
	}
	return out
}

// rowsOf is state[key], a list of objects that all have an id.
func rowsOf(state *Obj, key string) []*Obj {
	list := objects(py.Items(state.At(key)))
	for _, o := range list {
		o.At("id")
	}
	return list
}

// contains is `needle in hay`.
func contains(hay, needle any) bool {
	switch hay := hay.(type) {
	case string:
		s, ok := needle.(string)
		if !ok {
			py.Raise("TypeError", "'in <string>' requires string as left operand, not %s", py.TypeName(needle))
		}
		return strings.Contains(hay, s)
	case []any:
		return py.In(needle, hay...)
	case *Obj:
		requireHashable(needle)
		key, ok := needle.(string)
		return ok && hay.Has(key)
	}
	py.Raise("TypeError", "argument of type '%s' is not iterable", py.TypeName(hay))
	return false
}

// text is v where Python calls a method of str on it.
func text(v any) string {
	s, ok := v.(string)
	if !ok {
		py.Raise("AttributeError", "'%s' object has no attribute 'lower'", py.TypeName(v))
	}
	return s
}

func joinList(v any) string { return strings.Join(py.Strings(v), ", ") }

// number is an integer in a calculation; a bool counts as one, and a huge one saturates.
func number(v any) int {
	if b, ok := v.(bool); ok {
		if b {
			return 1
		}
		return 0
	}
	n, ok := py.ToInt(v)
	if !ok {
		py.Raise("TypeError", "'%s' object cannot be interpreted as an integer", py.TypeName(v))
	}
	return min(n, math.MaxInt-1)
}

// numberAt is o.get(key, 0).
func numberAt(o *Obj, key string) int {
	if !o.Has(key) {
		return 0
	}
	return number(o.V(key))
}

// asciiDigits is a run of what \d matches, any decimal digit of Unicode, in 0-9.
func asciiDigits(s string) string {
	return strings.Map(func(r rune) rune {
		for _, span := range unicode.Nd.R16 {
			if r >= rune(span.Lo) && r <= rune(span.Hi) {
				return '0' + (r-rune(span.Lo))%10
			}
		}
		for _, span := range unicode.Nd.R32 {
			if r >= rune(span.Lo) && r <= rune(span.Hi) {
				return '0' + (r-rune(span.Lo))%10
			}
		}
		return r
	}, s)
}

// digitsValue saturates.
func digitsValue(s string) int {
	n, err := strconv.Atoi(asciiDigits(s))
	if err != nil {
		return math.MaxInt - 1
	}
	return min(n, math.MaxInt-1)
}
