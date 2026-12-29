// Package py reproduces the parts of Python's standard library whose exact behavior the state, the notes, and the
// guard depend on. State files and notes written by the Python version must stay byte-identical.
package py

import (
	"errors"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Int is a JSON integer in its decimal digits, since Python's integers have no limit.
type Int string

// Object is a JSON object that keeps the order of its keys, like a Python dict.
type Object struct {
	keys   []string
	values map[string]any
}

func NewObject() *Object { return &Object{values: map[string]any{}} }

func (o *Object) Keys() []string { return o.keys }

func (o *Object) Get(key string) (any, bool) {
	v, ok := o.values[key]
	return v, ok
}

func (o *Object) Set(key string, value any) {
	if _, ok := o.values[key]; !ok {
		o.keys = append(o.keys, key)
	}
	o.values[key] = value
}

// Decode parses one JSON document as json.loads does: NaN and Infinity are numbers, the last of duplicate keys wins,
// and a lone surrogate escape is kept (as its three-byte encoding).
// The values are nil, bool, Int, float64, string, []any, and *Object.
func Decode(text string) (any, error) {
	if !utf8.ValidString(text) {
		return nil, errors.New("not UTF-8")
	}
	if strings.HasPrefix(text, "\uFEFF") {
		return nil, (&decoder{s: text}).fail("Unexpected UTF-8 BOM (decode using utf-8-sig)", 0)
	}
	d := &decoder{s: text}
	d.space()
	v, err := d.value(0)
	if err != nil {
		return nil, err
	}
	d.space()
	if d.i != len(d.s) {
		return nil, d.fail("Extra data", d.i)
	}
	return v, nil
}

// maxDepth is as deep as Python 3.14 goes at least, and far from the end of Go's stack, which nothing can recover from.
const maxDepth = 200000

type decoder struct {
	s string
	i int
}

// JSONError is a json.JSONDecodeError with the message of Python 3.13 and later.
type JSONError struct{ Message string }

func (e *JSONError) Error() string { return e.Message }

func (d *decoder) fail(msg string, at int) error {
	before := d.s[:min(at, len(d.s))]
	return &JSONError{fmt.Sprintf("%s: line %d column %d (char %d)", msg, strings.Count(before, "\n")+1,
		utf8.RuneCountInString(before[strings.LastIndexByte(before, '\n')+1:])+1, utf8.RuneCountInString(before))}
}

func (d *decoder) space() {
	for d.i < len(d.s) && strings.IndexByte(" \t\n\r", d.s[d.i]) >= 0 {
		d.i++
	}
}

func (d *decoder) peek() byte {
	if d.i < len(d.s) {
		return d.s[d.i]
	}
	return 0
}

func (d *decoder) value(depth int) (any, error) {
	if depth > maxDepth {
		return nil, d.fail("Nested too deeply", d.i)
	}
	switch c := d.peek(); {
	case c == '"':
		return d.str()
	case c == '{':
		return d.object(depth)
	case c == '[':
		return d.array(depth)
	case c == '-' || c >= '0' && c <= '9':
		if strings.HasPrefix(d.s[d.i:], "-Infinity") {
			d.i += len("-Infinity")
			return math.Inf(-1), nil
		}
		return d.number()
	}
	for word, v := range map[string]any{"null": nil, "true": true, "false": false, "NaN": math.NaN(), "Infinity": math.Inf(1)} {
		if strings.HasPrefix(d.s[d.i:], word) {
			d.i += len(word)
			return v, nil
		}
	}
	return nil, d.fail("Expecting value", d.i)
}

func (d *decoder) digits() int {
	start := d.i
	for d.peek() >= '0' && d.peek() <= '9' {
		d.i++
	}
	return d.i - start
}

func (d *decoder) number() (any, error) {
	start, float := d.i, false
	if d.peek() == '-' {
		d.i++
	}
	if d.peek() == '0' {
		d.i++
	} else if d.digits() == 0 {
		return nil, d.fail("Expecting value", start)
	}
	if mark := d.i; d.peek() == '.' {
		d.i++
		if d.digits() == 0 {
			d.i = mark
		} else {
			float = true
		}
	}
	if mark := d.i; d.peek() == 'e' || d.peek() == 'E' {
		d.i++
		if d.peek() == '+' || d.peek() == '-' {
			d.i++
		}
		if d.digits() == 0 {
			d.i = mark
		} else {
			float = true
		}
	}
	text := d.s[start:d.i]
	if !float {
		if text == "-0" {
			text = "0"
		}
		return Int(text), nil
	}
	f, err := strconv.ParseFloat(text, 64)
	if err != nil && !errors.Is(err, strconv.ErrRange) {
		return nil, d.fail("Expecting value", d.i)
	}
	return f, nil
}

func (d *decoder) hex4() (rune, bool) {
	if d.i+4 > len(d.s) {
		return 0, false
	}
	n, err := strconv.ParseUint(d.s[d.i:d.i+4], 16, 32)
	if err != nil {
		return 0, false
	}
	d.i += 4
	return rune(n), true
}

func (d *decoder) str() (string, error) {
	start := d.i
	d.i++
	var b strings.Builder
	for {
		if d.i >= len(d.s) {
			return "", d.fail("Unterminated string starting at", start)
		}
		c := d.s[d.i]
		switch {
		case c == '"':
			d.i++
			return b.String(), nil
		case c < 0x20:
			return "", d.fail("Invalid control character at", d.i)
		case c != '\\':
			b.WriteByte(c)
			d.i++
		default:
			escape := d.i
			d.i++
			if d.i >= len(d.s) {
				return "", d.fail("Unterminated string starting at", start)
			}
			e := d.s[d.i]
			d.i++
			if e != 'u' {
				at := strings.IndexByte(`"\/bfnrt`, e)
				if at < 0 {
					return "", d.fail(`Invalid \escape`, escape)
				}
				b.WriteByte("\"\\/\b\f\n\r\t"[at])
				continue
			}
			r, ok := d.hex4()
			if !ok {
				return "", d.fail(`Invalid \uXXXX escape`, escape+1)
			}
			if r >= 0xD800 && r < 0xDC00 && strings.HasPrefix(d.s[d.i:], `\u`) {
				mark := d.i
				d.i += 2
				if low, ok := d.hex4(); ok && low >= 0xDC00 && low < 0xE000 {
					r = 0x10000 + (r-0xD800)<<10 + (low - 0xDC00)
				} else {
					d.i = mark
				}
			}
			writeRune(&b, r)
		}
	}
}

// writeRune also writes a surrogate, which utf8.AppendRune would replace.
func writeRune(b *strings.Builder, r rune) {
	if r >= 0xD800 && r < 0xE000 {
		b.Write([]byte{0xE0 | byte(r>>12), 0x80 | byte(r>>6)&0x3F, 0x80 | byte(r)&0x3F})
		return
	}
	b.WriteRune(r)
}

func (d *decoder) array(depth int) (any, error) {
	d.i++
	out := []any{}
	d.space()
	if d.peek() == ']' {
		d.i++
		return out, nil
	}
	for {
		d.space()
		v, err := d.value(depth + 1)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
		d.space()
		switch d.peek() {
		case ',':
			comma := d.i
			d.i++
			if d.space(); d.peek() == ']' {
				return nil, d.fail("Illegal trailing comma before end of array", comma)
			}
		case ']':
			d.i++
			return out, nil
		default:
			return nil, d.fail("Expecting ',' delimiter", d.i)
		}
	}
}

func (d *decoder) object(depth int) (any, error) {
	d.i++
	out := NewObject()
	d.space()
	if d.peek() == '}' {
		d.i++
		return out, nil
	}
	for {
		d.space()
		if d.peek() != '"' {
			return nil, d.fail("Expecting property name enclosed in double quotes", d.i)
		}
		key, err := d.str()
		if err != nil {
			return nil, err
		}
		d.space()
		if d.peek() != ':' {
			return nil, d.fail("Expecting ':' delimiter", d.i)
		}
		d.i++
		d.space()
		v, err := d.value(depth + 1)
		if err != nil {
			return nil, err
		}
		out.Set(key, v)
		d.space()
		switch d.peek() {
		case ',':
			comma := d.i
			d.i++
			if d.space(); d.peek() == '}' {
				return nil, d.fail("Illegal trailing comma before end of object", comma)
			}
		case '}':
			d.i++
			return out, nil
		default:
			return nil, d.fail("Expecting ',' delimiter", d.i)
		}
	}
}

// Format holds the options of json.dumps. The zero value is not its default: see Default.
type Format struct {
	Item, Key string // the separators
	Indent    int    // 0 for one line
	ASCII     bool   // ensure_ascii
	Sort      bool   // sort_keys
}

// Default is json.dumps without options.
var Default = Format{Item: ", ", Key: ": ", ASCII: true}

// Encode writes a value made of the types of Decode and int as json.dumps does.
func Encode(v any, f Format) string {
	if f.Indent > 0 && f.Item == ", " {
		f.Item = "," // Python's default with an indent
	}
	var b strings.Builder
	f.write(&b, v, 0)
	return b.String()
}

func (f Format) line(b *strings.Builder, depth int) {
	if f.Indent > 0 {
		b.WriteByte('\n')
		b.WriteString(strings.Repeat(" ", f.Indent*depth))
	}
}

func (f Format) write(b *strings.Builder, v any, depth int) {
	switch v := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(strconv.FormatBool(v))
	case int:
		b.WriteString(strconv.Itoa(v))
	case Int:
		b.WriteString(string(v))
	case float64:
		b.WriteString(floatRepr(v))
	case string:
		writeString(b, v, f.ASCII)
	case []any:
		if len(v) == 0 {
			b.WriteString("[]")
			return
		}
		b.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				b.WriteString(f.Item)
			}
			f.line(b, depth+1)
			f.write(b, item, depth+1)
		}
		f.line(b, depth)
		b.WriteByte(']')
	case *Object:
		if len(v.keys) == 0 {
			b.WriteString("{}")
			return
		}
		keys := v.keys
		if f.Sort {
			// Byte order of UTF-8 is code point order, which Python sorts by.
			keys = append([]string(nil), keys...)
			sort.Strings(keys)
		}
		b.WriteByte('{')
		for i, key := range keys {
			if i > 0 {
				b.WriteString(f.Item)
			}
			f.line(b, depth+1)
			writeString(b, key, f.ASCII)
			b.WriteString(f.Key)
			f.write(b, v.values[key], depth+1)
		}
		f.line(b, depth)
		b.WriteByte('}')
	default:
		panic(fmt.Sprintf("py.Encode: unsupported type %T", v))
	}
}

func floatRepr(f float64) string {
	switch {
	case math.IsNaN(f):
		return "NaN"
	case math.IsInf(f, 1):
		return "Infinity"
	case math.IsInf(f, -1):
		return "-Infinity"
	}
	// float.__repr__ uses an exponent below 1e-4 and from 1e16.
	if a := math.Abs(f); a != 0 && (a < 1e-4 || a >= 1e16) {
		return strconv.FormatFloat(f, 'e', -1, 64)
	}
	s := strconv.FormatFloat(f, 'f', -1, 64)
	if !strings.Contains(s, ".") {
		s += ".0"
	}
	return s
}

func writeString(b *strings.Builder, s string, ascii bool) {
	b.WriteByte('"')
	for i := 0; i < len(s); {
		r, size := decodeRune(s[i:])
		switch {
		case r == '"' || r == '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case r < 0x20 && strings.ContainsRune("\b\f\n\r\t", r):
			b.WriteByte('\\')
			b.WriteByte("bfnrt"[strings.IndexRune("\b\f\n\r\t", r)])
		case r < 0x20 || ascii && r > 0x7E && r < 0x10000:
			fmt.Fprintf(b, `\u%04x`, r)
		case ascii && r >= 0x10000:
			fmt.Fprintf(b, `\u%04x\u%04x`, 0xD800+(r-0x10000)>>10, 0xDC00+(r-0x10000)&0x3FF)
		default:
			b.WriteString(s[i : i+size])
		}
		i += size
	}
	b.WriteByte('"')
}

// decodeRune is utf8.DecodeRuneInString that also reads the surrogates written by writeRune.
func decodeRune(s string) (rune, int) {
	if len(s) >= 3 && s[0] == 0xED && s[1] >= 0xA0 && s[1] <= 0xBF {
		return 0xD000 | rune(s[1]&0x3F)<<6 | rune(s[2]&0x3F), 3
	}
	return utf8.DecodeRuneInString(s)
}
