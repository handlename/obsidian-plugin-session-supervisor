package py

import (
	"strings"
	"unicode"
)

// IsSpace is str.isspace of one character, also what `\s` matches and strip() removes.
func IsSpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1C && r <= 0x1F }

// IsWord reports whether `\w` matches r.
func IsWord(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r) }

// IsDecimal reports whether `\d` matches r: any decimal digit, not only 0-9.
func IsDecimal(r rune) bool { return unicode.IsDigit(r) }

// The characters that str.isdigit accepts and `\d` does not: superscripts, circled digits, and the like.
var otherDigits = [][2]rune{
	{0xB2, 0xB3}, {0xB9, 0xB9}, {0x1369, 0x1371}, {0x19DA, 0x19DA}, {0x2070, 0x2070}, {0x2074, 0x2079},
	{0x2080, 0x2089}, {0x2460, 0x2468}, {0x2474, 0x247C}, {0x2488, 0x2490}, {0x24EA, 0x24EA}, {0x24F5, 0x24FD},
	{0x24FF, 0x24FF}, {0x2776, 0x277E}, {0x2780, 0x2788}, {0x278A, 0x2792}, {0x10A40, 0x10A43}, {0x10E60, 0x10E68},
	{0x11052, 0x1105A}, {0x1F100, 0x1F10A},
}

// IsDigits is str.isdigit.
func IsDigits(s string) bool {
	for _, r := range s {
		ok := unicode.IsDigit(r)
		for _, span := range otherDigits {
			ok = ok || r >= span[0] && r <= span[1]
		}
		if !ok {
			return false
		}
	}
	return s != ""
}

func Strip(s string) string  { return strings.TrimFunc(s, IsSpace) }
func LStrip(s string) string { return strings.TrimLeftFunc(s, IsSpace) }
func RStrip(s string) string { return strings.TrimRightFunc(s, IsSpace) }

// SplitLines is str.splitlines: many more characters than a newline end a line.
func SplitLines(s string) []string {
	var lines []string
	start, runes := 0, []rune(s)
	for i := 0; i < len(runes); i++ {
		switch r := runes[i]; {
		case r >= '\n' && r <= '\r', r >= 0x1C && r <= 0x1E, r == 0x85, r == 0x2028, r == 0x2029:
			lines = append(lines, string(runes[start:i]))
			if r == '\r' && i+1 < len(runes) && runes[i+1] == '\n' {
				i++
			}
			start = i + 1
		}
	}
	if start < len(runes) {
		lines = append(lines, string(runes[start:]))
	}
	return lines
}

// Repr is repr() of a string.
func Repr(s string) string {
	quote := '\''
	if strings.ContainsRune(s, '\'') && !strings.ContainsRune(s, '"') {
		quote = '"'
	}
	var b strings.Builder
	b.WriteRune(quote)
	for _, r := range s {
		switch {
		case r == quote || r == '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == ' ' || unicode.IsPrint(r):
			b.WriteRune(r)
		case r < 0x100:
			b.WriteString(hexEscape('x', r, 2))
		case r < 0x10000:
			b.WriteString(hexEscape('u', r, 4))
		default:
			b.WriteString(hexEscape('U', r, 8))
		}
	}
	b.WriteRune(quote)
	return b.String()
}

func hexEscape(kind byte, r rune, width int) string {
	out := make([]byte, width)
	for i := width - 1; i >= 0; i-- {
		out[i] = "0123456789abcdef"[r&15]
		r >>= 4
	}
	return `\` + string(kind) + string(out)
}

// ReprList is repr() of a list of strings.
func ReprList(items []string) string {
	out := make([]string, len(items))
	for i, item := range items {
		out[i] = Repr(item)
	}
	return "[" + strings.Join(out, ", ") + "]"
}
