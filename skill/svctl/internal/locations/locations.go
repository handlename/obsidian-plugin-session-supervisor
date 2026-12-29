// Package locations reads the `## Locations` section of a supervisor directory's CLAUDE.md.
package locations

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	heading      = "## Locations"
	vaultDir     = "vault"
	templatesDir = "_templates"
)

var (
	rootKeys      = []string{"clone_root", "work_root", "worktree_root"}
	vaultRelKeys  = []string{"dashboard", "templates", "attachments", "root"}
	herdrNameKeys = []string{"name_prefix", "herdr_space"}
	knownKeys     = slices.Concat(rootKeys, []string{"vault", "reference"}, vaultRelKeys, herdrNameKeys, []string{"advisor"})
	namePrefixRE  = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,22}[-_]$`)
	entryRE       = regexp.MustCompile(`^- ([A-Za-z_]+):(.*)$`)
	headingRE     = regexp.MustCompile(`^#{1,2} `)
	errNotUTF8    = errors.New("CLAUDE.md is not UTF-8")
	newlines      = strings.NewReplacer("\r\n", "\n", "\r", "\n")
)

// Error is an invalid setting, which the user fixes in CLAUDE.md.
type Error struct{ Lines []string }

func (e *Error) Error() string { return strings.Join(e.Lines, "; ") }

// Unusable reports whether err means that the settings are invalid or CLAUDE.md cannot be read. Any other error (text
// that is not UTF-8) is unexpected and fails the command.
func Unusable(err error) bool {
	var invalid *Error
	var path *fs.PathError
	return errors.As(err, &invalid) || errors.As(err, &path)
}

// StripIgnored blanks out fenced blocks and HTML comments, keeping line numbers. `<!--` in a code span opens no
// comment. A comment opened on a quoted (`>`) line ends with that line, as an HTML block ends with its block quote.
func StripIgnored(lines []string) []string {
	out := make([]string, 0, len(lines))
	fence, inComment := "", false
	for _, line := range lines {
		if fence != "" {
			if rest, ok := strings.CutPrefix(py.Strip(line), fence); ok && py.Strip(rest) == "" {
				fence = ""
			}
			out = append(out, "")
			continue
		}
		if !inComment {
			if fence = openingFence(line); fence != "" {
				out = append(out, "")
				continue
			}
		}
		var kept strings.Builder
		for rest := line; rest != ""; {
			if inComment {
				end := strings.Index(rest, "-->")
				if end < 0 {
					break
				}
				rest, inComment = rest[end+3:], false
				continue
			}
			start, end, comment := nextCodeSpanOrComment(rest)
			if comment {
				kept.WriteString(rest[:start])
				inComment = true
			} else {
				kept.WriteString(rest[:end])
			}
			rest = rest[end:]
		}
		if inComment && strings.HasPrefix(py.LStrip(line), ">") {
			inComment = false
		}
		out = append(out, kept.String())
	}
	return out
}

func openingFence(line string) string {
	line = py.LStrip(line)
	for _, mark := range []string{"`", "~"} {
		if n := len(line) - len(strings.TrimLeft(line, mark)); n >= 3 {
			return line[:n]
		}
	}
	return ""
}

// nextCodeSpanOrComment finds the first code span (closed by a run of as many backticks) or `<!--` in s. Without one,
// it returns the whole of s as text.
func nextCodeSpanOrComment(s string) (start, end int, comment bool) {
	for i := 0; i < len(s); {
		if strings.HasPrefix(s[i:], "<!--") {
			return i, i + 4, true
		}
		if s[i] != '`' {
			i++
			continue
		}
		n := backticks(s[i:])
		for j := i + n; j < len(s); {
			run := backticks(s[j:])
			if run == n {
				return i, j + n, false
			}
			j += max(run, 1)
		}
		i += n
	}
	return len(s), len(s), false
}

func backticks(s string) int { return len(s) - len(strings.TrimLeft(s, "`")) }

// Parse returns the values of the section, or the errors of an invalid one. A missing key is absent from the values.
func Parse(text string) (map[string]string, []string) {
	lines := StripIgnored(py.SplitLines(text))
	var heads []int
	for i, line := range lines {
		if py.RStrip(line) == heading {
			heads = append(heads, i)
		}
	}
	values := map[string]string{}
	if len(heads) == 0 {
		return values, nil
	}
	var errs []string
	for _, i := range heads[1:] {
		errs = append(errs, fmt.Sprintf("CLAUDE.md:%d: duplicate '%s' heading", i+1, heading))
	}
	if errs != nil {
		return nil, errs
	}
	for i := heads[0] + 1; i < len(lines); i++ {
		line := py.RStrip(lines[i])
		if headingRE.MatchString(line) {
			break
		}
		m := entryRE.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		key, value := m[1], py.Strip(m[2])
		if msg := check(key, value, values); msg != "" {
			errs = append(errs, fmt.Sprintf("CLAUDE.md:%d: %s", i+1, msg))
			continue
		}
		values[key] = value
	}
	templates, ok := values["templates"]
	if !ok {
		templates = templatesDir
	}
	if root := values["root"]; root != "" && (root == templates || strings.HasPrefix(root, templates+"/")) {
		errs = append(errs, fmt.Sprintf("CLAUDE.md: root %s must not be the template folder %s or inside it", py.Repr(root), py.Repr(templates)))
	}
	if errs != nil {
		return nil, errs
	}
	return values, nil
}

func check(key, value string, seen map[string]string) string {
	_, dup := seen[key]
	switch {
	case !slices.Contains(knownKeys, key):
		return fmt.Sprintf("unknown key %s (use %s)", py.Repr(key), py.ReprList(knownKeys))
	case dup:
		return "duplicate key " + py.Repr(key)
	case key == "name_prefix":
		if !namePrefixRE.MatchString(value) {
			return "name_prefix must be 2-24 characters of a-z 0-9 - _, start with a letter or digit, and end in - or _, got " + py.Repr(value)
		}
	case key == "herdr_space":
		if value == "" {
			return "herdr_space must not be empty"
		}
	case slices.Contains(vaultRelKeys, key):
		if !vaultRelative(value) || (key == "dashboard") != strings.HasSuffix(value, ".md") {
			ending := ""
			if key == "dashboard" {
				ending = " ending in .md"
			}
			return fmt.Sprintf("%s must be a path relative to the vault without '..'%s, got %s", key, ending, py.Repr(value))
		}
	case !strings.HasPrefix(value, "/") && value != "~" && !strings.HasPrefix(value, "~/"):
		return fmt.Sprintf("%s must be an absolute path or start with ~, got %s", key, py.Repr(value))
	}
	return ""
}

func vaultRelative(value string) bool {
	if value == "" || value[0] == '/' || value[0] == '~' {
		return false
	}
	for _, part := range strings.Split(value, "/") {
		if part == "" || part == "." || part == ".." {
			return false
		}
	}
	return true
}

// Real is the path with ~ expanded and its symlinks resolved.
func Real(path string) string { return py.RealPath(py.ExpandUser(path)) }

// Under reports whether path is root or lies in it, after resolving symlinks.
func Under(path, root string) bool {
	path, root = Real(path), Real(root)
	return path == root || strings.HasPrefix(path, strings.TrimRight(root, "/")+"/")
}

// Dir holds the settings of one supervisor directory.
type Dir struct {
	path   string // absolute
	values map[string]string
}

// Read reads <dir>/CLAUDE.md; a missing file has no settings.
func Read(dir string) (*Dir, error) {
	d := &Dir{path: py.AbsPath(dir)}
	path := py.Join(dir, "CLAUDE.md")
	data, err := os.ReadFile(path)
	if err != nil {
		if _, stat := os.Stat(path); stat == nil {
			return nil, err
		}
	}
	if !utf8.Valid(data) {
		return nil, errNotUTF8
	}
	values, errs := Parse(newlines.Replace(string(data)))
	if errs != nil {
		return nil, &Error{errs}
	}
	d.values = values
	return d, nil
}

// NamePrefix is the prefix of every Herdr terminal name of this supervisor ("" without one).
func (d *Dir) NamePrefix() string { return d.values["name_prefix"] }

// Vault is the vault's absolute path, <dir>/vault without `vault`.
func (d *Dir) Vault() (string, error) {
	value, ok := d.values["vault"]
	if !ok {
		return py.Join(d.path, vaultDir), nil
	}
	vault := Real(value)
	defaults := map[string]string{
		"clone_root":    "~/src",
		"work_root":     py.Join(py.Dir(d.path), py.Base(d.path)+"-work"),
		"worktree_root": "~/.claude-worktrees",
	}
	for _, key := range rootKeys {
		root, ok := d.values[key]
		if !ok {
			root = defaults[key]
		}
		if root = Real(root); Under(vault, root) || Under(root, vault) {
			return "", &Error{[]string{fmt.Sprintf("vault %s and %s %s are nested", vault, key, root)}}
		}
	}
	return vault, nil
}

// Notes is the folder of the supervisor's notes (<vault>/<root>, or the vault without root) and the resolved
// reference file ("" without one), which must lie outside both the directory and the notes.
func (d *Dir) Notes() (notes, reference string, err error) {
	if notes, err = d.Vault(); err != nil {
		return "", "", err
	}
	if root := d.values["root"]; root != "" {
		notes = py.Join(notes, root)
	}
	if value, ok := d.values["reference"]; ok {
		reference = Real(value)
		if Under(reference, d.path) || Under(reference, notes) {
			return "", "", &Error{[]string{fmt.Sprintf("reference %s must be outside the supervisor directory %s and the notes folder %s", reference, d.path, notes)}}
		}
	}
	return notes, reference, nil
}

// DefaultVault is the vault of a directory whose settings are unusable.
func DefaultVault(dir string) string { return py.Join(dir, vaultDir) }
