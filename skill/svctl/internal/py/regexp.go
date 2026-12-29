package py

import (
	"regexp"
	"strings"
)

// RE is a pattern of Python's re for str: \d, \w, and \s stand for Unicode characters and a final $ also matches before
// a last newline. Look-around and back-references do not exist; a pattern that needs them has to be written as code.
type RE struct{ search, match, full *regexp.Regexp }

const (
	spaceSet = `\s\x0b\x1c-\x1f\x{85}\p{Z}`
	wordSet  = `\p{L}\p{N}_`
)

// Compile translates a Python pattern and panics when RE2 cannot express it. `flags` are those of RE2, such as "i", "s"
// (re.S), and "m" (re.M).
func Compile(pattern string, flags ...string) *RE {
	prefix := ""
	if f := strings.Join(flags, ""); f != "" {
		prefix = "(?" + f + ")"
	}
	multiline := strings.Contains(prefix, "m")
	p := translate(pattern, multiline)
	return &RE{regexp.MustCompile(prefix + p), regexp.MustCompile(prefix + `\A(?:` + p + `)`), regexp.MustCompile(prefix + `\A(?:` + translate(pattern, multiline) + `)\z`)}
}

func translate(p string, multiline bool) string {
	var b strings.Builder
	class := false
	for i := 0; i < len(p); i++ {
		c := p[i]
		switch {
		case c == '\\' && i+1 < len(p):
			i++
			switch p[i] {
			case 'd':
				b.WriteString(`\p{Nd}`)
			case 'D':
				b.WriteString(`\P{Nd}`)
			case 'w':
				b.WriteString(inClass(class, wordSet, false))
			case 'W':
				b.WriteString(inClass(class, wordSet, true))
			case 's':
				b.WriteString(inClass(class, spaceSet, false))
			case 'S':
				b.WriteString(inClass(class, spaceSet, true))
			case 'Z':
				b.WriteString(`\z`)
			case 'u':
				b.WriteString(`\x{` + p[i+1:i+5] + `}`)
				i += 4
			case 'b':
				panic("py.Compile: \\b of Python knows Unicode, that of RE2 does not: " + p)
			default:
				b.WriteString(p[i-1 : i+1])
			}
		case class:
			b.WriteByte(c)
			class = c != ']'
		case c == '[':
			class = true
			b.WriteByte(c)
			if i+1 < len(p) && p[i+1] == '^' {
				i++
				b.WriteByte('^')
			}
			if i+1 < len(p) && p[i+1] == ']' {
				i++
				b.WriteString(`\]`)
			}
		case c == '$' && !multiline:
			b.WriteString(`(?:\n?\z)`)
		default:
			b.WriteByte(c)
		}
	}
	return b.String()
}

func inClass(class bool, set string, negated bool) string {
	switch {
	case !class && negated:
		return "[^" + set + "]"
	case !class:
		return "[" + set + "]"
	case negated:
		panic("py.Compile: a negated set inside a class")
	}
	return set
}

// M is a match object.
type M struct {
	s     string
	index []int
}

func newMatch(s string, index []int) *M {
	if index == nil {
		return nil
	}
	return &M{s, index}
}

// Search is re.search, Match re.match, and FullMatch re.fullmatch; nil without a match.
func (r *RE) Search(s string) *M    { return newMatch(s, r.search.FindStringSubmatchIndex(s)) }
func (r *RE) Match(s string) *M     { return newMatch(s, r.match.FindStringSubmatchIndex(s)) }
func (r *RE) FullMatch(s string) *M { return newMatch(s, r.full.FindStringSubmatchIndex(s)) }

// Test reports whether the pattern is found anywhere.
func (r *RE) Test(s string) bool { return r.search.MatchString(s) }

// FindAll is re.finditer.
func (r *RE) FindAll(s string) []*M {
	var out []*M
	for _, index := range r.search.FindAllStringSubmatchIndex(s, -1) {
		out = append(out, newMatch(s, index))
	}
	return out
}

// Sub is re.sub with a function.
func (r *RE) Sub(s string, replace func(m *M) string) string {
	var b strings.Builder
	end := 0
	for _, m := range r.FindAll(s) {
		b.WriteString(s[end:m.Start(0)])
		b.WriteString(replace(m))
		end = m.End(0)
	}
	return b.String() + s[end:]
}

// Group is m.group(i), "" for a group that took no part.
func (m *M) Group(i int) string {
	if !m.Has(i) {
		return ""
	}
	return m.s[m.index[2*i]:m.index[2*i+1]]
}

// Has reports whether group i took part in the match; when not, m.group(i) is None.
func (m *M) Has(i int) bool { return m.index[2*i] >= 0 }

// V is m.group(i) as a value: nil for a group that took no part.
func (m *M) V(i int) any {
	if !m.Has(i) {
		return nil
	}
	return m.Group(i)
}

// Start and End are byte offsets, unlike in Python.
func (m *M) Start(i int) int { return m.index[2*i] }
func (m *M) End(i int) int   { return m.index[2*i+1] }

// Escape is re.escape.
func Escape(s string) string { return regexp.QuoteMeta(s) }
