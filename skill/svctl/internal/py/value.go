package py

import (
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Exception is a Python exception that malformed input raises, such as a missing key. Functions panic with it, and the
// command line turns it into an error line (see supervisor.Main).
type Exception struct{ Type, Message string }

func (e *Exception) Error() string { return e.Type + ": " + e.Message }

func Raise(kind, format string, args ...any) { panic(&Exception{kind, fmt.Sprintf(format, args...)}) }

// Obj builds an object from alternating keys and values, in this order.
func Obj(pairs ...any) *Object {
	o := NewObject()
	for i := 0; i < len(pairs); i += 2 {
		o.Set(pairs[i].(string), pairs[i+1])
	}
	return o
}

// V is o.get(key): nil when the key is missing (or o itself is).
func (o *Object) V(key string) any {
	if o == nil {
		return nil
	}
	return o.values[key]
}

// At is o[key]: it raises KeyError when the key is missing.
func (o *Object) At(key string) any {
	v, ok := o.values[key]
	if !ok {
		Raise("KeyError", "%s", Repr(key))
	}
	return v
}

// S is the string at key, "" when the value is no string.
func (o *Object) S(key string) string { s, _ := o.V(key).(string); return s }

// O is the object at key, nil (which reads as empty) when the value is no object.
func (o *Object) O(key string) *Object { v, _ := o.V(key).(*Object); return v }

// L is the list at key, nil when the value is no list.
func (o *Object) L(key string) []any { v, _ := o.V(key).([]any); return v }

func (o *Object) Has(key string) bool {
	if o == nil {
		return false
	}
	_, ok := o.values[key]
	return ok
}

func (o *Object) Len() int {
	if o == nil {
		return 0
	}
	return len(o.keys)
}

// Del is o.pop(key, None).
func (o *Object) Del(key string) any {
	v, ok := o.values[key]
	if ok {
		delete(o.values, key)
		o.keys = slices.DeleteFunc(slices.Clone(o.keys), func(k string) bool { return k == key })
	}
	return v
}

// Copy is dict(o, **more): a shallow copy with the pairs set.
func (o *Object) Copy(pairs ...any) *Object {
	out := NewObject()
	out.Update(o)
	out.Update(Obj(pairs...))
	return out
}

// Update is o.update(other).
func (o *Object) Update(other *Object) {
	if other != nil {
		for _, k := range other.keys {
			o.Set(k, other.values[k])
		}
	}
}

// SortedKeys is sorted(o).
func (o *Object) SortedKeys() []string {
	if o == nil {
		return nil
	}
	keys := slices.Clone(o.keys)
	slices.Sort(keys)
	return keys
}

// DeepCopy is copy.deepcopy.
func DeepCopy(v any) any {
	switch v := v.(type) {
	case *Object:
		if v == nil {
			return v
		}
		out := NewObject()
		for _, k := range v.keys {
			out.Set(k, DeepCopy(v.values[k]))
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, item := range v {
			out[i] = DeepCopy(item)
		}
		return out
	}
	return v
}

// List is a list of strings as a value.
func List(items []string) []any {
	out := make([]any, len(items))
	for i, s := range items {
		out[i] = s
	}
	return out
}

// Strings is the strings of a list; it raises TypeError on another value.
func Strings(v any) []string {
	items := Items(v)
	out := make([]string, len(items))
	for i, item := range items {
		s, ok := item.(string)
		if !ok {
			Raise("TypeError", "expected str instance, %s found", TypeName(item))
		}
		out[i] = s
	}
	return out
}

// Items is what `for x in v` goes over: the items of a list, the keys of an object, the characters of a string.
func Items(v any) []any {
	switch v := v.(type) {
	case []any:
		return v
	case *Object:
		return List(v.Keys())
	case string:
		out := make([]any, 0, len(v))
		for _, r := range v {
			out = append(out, string(r))
		}
		return out
	}
	Raise("TypeError", "'%s' object is not iterable", TypeName(v))
	return nil
}

// Dict is v as an object where Python calls a method of dict; it raises AttributeError on another value.
func Dict(v any) *Object {
	o, ok := v.(*Object)
	if !ok || o == nil {
		Raise("AttributeError", "'%s' object has no attribute 'get'", TypeName(v))
	}
	return o
}

// Or is `v or other`.
func Or(v, other any) any {
	if Truthy(v) {
		return v
	}
	return other
}

func TypeName(v any) string {
	switch v := v.(type) {
	case nil:
		return "NoneType"
	case bool:
		return "bool"
	case int, Int:
		return "int"
	case float64:
		return "float"
	case string:
		return "str"
	case []any:
		return "list"
	case *Object:
		if v == nil {
			return "NoneType"
		}
		return "dict"
	}
	return fmt.Sprintf("%T", v)
}

func Truthy(v any) bool {
	switch v := v.(type) {
	case nil:
		return false
	case bool:
		return v
	case int:
		return v != 0
	case Int:
		return v != "0"
	case float64:
		return v != 0
	case string:
		return v != ""
	case []any:
		return len(v) > 0
	case *Object:
		return v.Len() > 0
	}
	return true
}

// IsInt reports isinstance(v, int) and not isinstance(v, bool).
func IsInt(v any) bool {
	switch v.(type) {
	case int, Int:
		return true
	}
	return false
}

// ToInt is the value of an integer that fits an int. An integer beyond that range saturates.
func ToInt(v any) (int, bool) {
	switch v := v.(type) {
	case int:
		return v, true
	case Int:
		n, err := strconv.Atoi(string(v))
		if err != nil && n == 0 {
			return 0, false
		}
		return n, true
	}
	return 0, false
}

func number(v any) (float64, bool) {
	switch v := v.(type) {
	case bool:
		if v {
			return 1, true
		}
		return 0, true
	case float64:
		return v, true
	case int:
		return float64(v), true
	case Int:
		f, _ := strconv.ParseFloat(string(v), 64)
		return f, true
	}
	return 0, false
}

// Equal is a == b.
func Equal(a, b any) bool {
	switch x := a.(type) {
	case nil:
		return b == nil
	case string:
		y, ok := b.(string)
		return ok && x == y
	case []any:
		y, ok := b.([]any)
		return ok && slices.EqualFunc(x, y, Equal)
	case *Object:
		y, ok := b.(*Object)
		if !ok || x.Len() != y.Len() {
			return false
		}
		if x == nil || y == nil {
			return x == y
		}
		for k, v := range x.values {
			if w, ok := y.values[k]; !ok || !Equal(v, w) {
				return false
			}
		}
		return true
	}
	if IsInt(a) && IsInt(b) {
		return intText(a) == intText(b)
	}
	x, ok1 := number(a)
	y, ok2 := number(b)
	return ok1 && ok2 && x == y
}

func intText(v any) string {
	if n, ok := v.(int); ok {
		return strconv.Itoa(n)
	}
	return string(v.(Int))
}

// In is v in items.
func In(v any, items ...any) bool {
	return slices.ContainsFunc(items, func(item any) bool { return Equal(v, item) })
}

// InStrings is v in a tuple of strings.
func InStrings(v any, items []string) bool {
	s, ok := v.(string)
	return ok && slices.Contains(items, s)
}

// ReprV is repr() of any value.
func ReprV(v any) string {
	switch v := v.(type) {
	case nil:
		return "None"
	case bool:
		if v {
			return "True"
		}
		return "False"
	case int, Int:
		return intText(v)
	case float64:
		switch {
		case math.IsNaN(v):
			return "nan"
		case math.IsInf(v, 1):
			return "inf"
		case math.IsInf(v, -1):
			return "-inf"
		}
		return floatRepr(v)
	case string:
		return Repr(v)
	case []any:
		out := make([]string, len(v))
		for i, item := range v {
			out[i] = ReprV(item)
		}
		return "[" + strings.Join(out, ", ") + "]"
	case *Object:
		if v == nil {
			return "None"
		}
		out := make([]string, len(v.keys))
		for i, k := range v.keys {
			out[i] = Repr(k) + ": " + ReprV(v.values[k])
		}
		return "{" + strings.Join(out, ", ") + "}"
	}
	panic(fmt.Sprintf("py.ReprV: unsupported type %T", v))
}

// Str is str() of any value, and what an f-string shows for it.
func Str(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	return ReprV(v)
}

// Len is len() of a string: its number of characters.
func Len(s string) int { return utf8.RuneCountInString(s) }

// Slice is s[from:to] for from, to >= 0, counted in characters. A negative to means the end.
func Slice(s string, from, to int) string {
	runes := []rune(s)
	if to < 0 || to > len(runes) {
		to = len(runes)
	}
	if from >= to {
		return ""
	}
	return string(runes[from:to])
}

// Split is s.split(): the words between runs of whitespace.
func Split(s string) []string { return strings.FieldsFunc(s, IsSpace) }

// Lines reads like Python's text mode: \r\n and \r become \n.
var Newlines = strings.NewReplacer("\r\n", "\n", "\r", "\n")
