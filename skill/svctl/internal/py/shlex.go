package py

import (
	"errors"
	"strings"
	"unicode"
)

// ShellTokens splits a command as shlex.shlex(posix=True, punctuation_chars="();<>|&\n") does with
// whitespace " \t\r", whitespace_split, and no comments: runs of punctuation are tokens of their own.
func ShellTokens(command string) ([]string, error) {
	const punctuation = "();<>|&\n"
	var tokens []string
	var token strings.Builder
	quoted := false // whether the token had quotes, so that '' is a token
	emit := func() {
		if token.Len() > 0 || quoted {
			tokens = append(tokens, token.String())
		}
		token.Reset()
		quoted = false
	}
	const between, word, punct = ' ', 'a', 'c'
	state, afterEscape := rune(between), rune(between)
	for _, r := range command {
		switch state {
		case '\'', '"':
			switch {
			case r == state:
				state = word
			case r == '\\' && state == '"':
				afterEscape, state = state, '\\'
			default:
				token.WriteRune(r)
			}
			continue
		case '\\':
			if afterEscape == '"' && r != '\\' && r != '"' {
				token.WriteRune('\\')
			}
			token.WriteRune(r)
			state = afterEscape
			continue
		}
		isPunct := strings.ContainsRune(punctuation, r)
		if state != between && (state == punct) != isPunct {
			emit()
			state = between
		}
		switch {
		case strings.ContainsRune(" \t\r", r):
			emit()
			state = between
		case isPunct:
			token.WriteRune(r)
			state = punct
		case r == '\\':
			afterEscape, state = word, '\\'
		case r == '\'' || r == '"':
			quoted, state = true, r
		default:
			token.WriteRune(r)
			state = word
		}
	}
	switch state {
	case '\'', '"':
		return nil, errors.New("No closing quotation")
	case '\\':
		return nil, errors.New("No escaped character")
	}
	emit()
	return tokens, nil
}

// Quote is shlex.quote.
func Quote(s string) string {
	safe := func(r rune) bool {
		return r < unicode.MaxASCII && (IsWord(r) || strings.ContainsRune("@%+=:,./-", r))
	}
	if s != "" && strings.IndexFunc(s, func(r rune) bool { return !safe(r) }) < 0 {
		return s
	}
	return "'" + strings.ReplaceAll(s, "'", `'"'"'`) + "'"
}
