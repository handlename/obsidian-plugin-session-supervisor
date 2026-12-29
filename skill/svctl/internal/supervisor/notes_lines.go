package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	overviewSection = "概要"
	uaSection       = "アクション"
	stSection       = "サブタスク"
	artSection      = "成果物"
	logSection      = "ログ"
	knSection       = "知見"
	reportSection   = "完了報告"
	doneWhenSection = "完了条件"
)

var (
	noteSections = []string{overviewSection, doneWhenSection, knSection, stSection, uaSection, artSection, reportSection, "関連ノート", "関連資料", logSection}
	// A project note gets these sections only when something is written into them (ensureSection).
	projectOmittedSections = []string{reportSection, doneWhenSection, stSection, uaSection, artSection}

	uaBlockRE = py.Compile(`(?:ua|aa)-\d+`)
	stBlockRE = py.Compile(`st-\d+`)
)

// noteEdit is the body of a note while an op changes it.
type noteEdit struct {
	lines    []string
	now      string
	rev      any
	index    int
	problems []string
}

func (n *noteEdit) problem(format string, a ...any) {
	n.problems = append(n.problems, fmt.Sprintf(format, a...))
}

// splitNote is the frontmatter with its `---` lines, and the body.
func splitNote(text string) (head, body string) {
	fm := splitFrontmatter(text)
	if fm == nil || fm.end < 0 {
		return "", text
	}
	return strings.Join(fm.lines[:fm.end+1], ""), strings.Join(fm.lines[fm.end+1:], "")
}

func sectionSpan(lines []string, title string) (head, end int, ok bool) {
	stripped := locations.StripIgnored(lines)
	heads := sectionHeads(stripped, "## "+title)
	if len(heads) == 0 {
		return 0, 0, false
	}
	return heads[0], sectionEnd(stripped, heads[0]), true
}

// ensureSection is the head and end of the section; it creates it before the next existing section in noteSections order.
func (n *noteEdit) ensureSection(title string) (head, end int, err error) {
	if head, end, ok := sectionSpan(n.lines, title); ok {
		return head, end, nil
	}
	pos := -1
	for _, later := range noteSections[slices.Index(noteSections, title)+1:] {
		if head, _, ok := sectionSpan(n.lines, later); ok && (pos < 0 || head < pos) {
			pos = head
		}
	}
	block := []string{"## " + title, ""}
	if pos < 0 {
		for len(n.lines) > 0 && blank(n.lines[len(n.lines)-1]) {
			n.lines = n.lines[:len(n.lines)-1]
		}
		pos = len(n.lines)
	}
	if pos > 0 && !blank(n.lines[pos-1]) {
		block = append([]string{""}, block...)
	}
	n.lines = slices.Insert(n.lines, pos, block...)
	head, end, ok := sectionSpan(n.lines, title)
	if !ok {
		return 0, 0, fail("`## %s` cannot be written: an unclosed code fence or `<!--` in the note hides it", title)
	}
	return head, end, nil
}

// hiddenSections is the titles of the sections of the note text before that the note text after does not show any more.
func hiddenSections(before, after string) []string {
	_, bodyBefore := splitNote(before)
	_, bodyAfter := splitNote(after)
	shown := parseSections(bodyAfter)
	return slices.DeleteFunc(slices.Clone(parseSections(bodyBefore).Keys()), shown.Has)
}

// lastText is the index of the last non-blank line in lines[from:to], or other.
func lastText(lines []string, from, to, other int) int {
	for i := to - 1; i >= from; i-- {
		if !blank(lines[i]) {
			return i
		}
	}
	return other
}

// insertInSection appends rows after the last non-blank line of the section, keeping a blank line before the next heading.
func (n *noteEdit) insertInSection(title string, rows []string) error {
	head, end, err := n.ensureSection(title)
	if err != nil {
		return err
	}
	last := lastText(n.lines, head+1, end, head)
	var block []string
	if last == head {
		block = []string{""}
	}
	block = append(block, rows...)
	if last+1 >= len(n.lines) || !blank(n.lines[last+1]) {
		block = append(block, "")
	}
	n.lines = slices.Insert(n.lines, last+1, block...)
	return nil
}

// putBlock inserts block at pos with a blank line before and after it.
func (n *noteEdit) putBlock(pos int, block []string) {
	block = slices.Clone(block)
	if pos > 0 && !blank(n.lines[pos-1]) {
		block = append([]string{""}, block...)
	}
	if pos >= len(n.lines) || !blank(n.lines[pos]) {
		block = append(block, "")
	}
	n.lines = slices.Insert(n.lines, pos, block...)
}

// hasBlockID reports a line that ends with the block id ^id.
func hasBlockID(line, id string) bool {
	for {
		if strings.HasSuffix(line, "^"+id) {
			return true
		}
		if !strings.HasSuffix(line, " ") && !strings.HasSuffix(line, "\t") {
			return false
		}
		line = line[:len(line)-1]
	}
}

// hasBlock reports whether the note has the block of an op: an action, a subtask, or a line with this block id. It may
// repair the action section of lines (restoreDisplacedMeta).
func hasBlock(lines []string, id string) bool {
	switch {
	case uaBlockRE.FullMatch(id) != nil:
		return findUA(lines, strings.ToUpper(id)) != nil
	case stBlockRE.FullMatch(id) != nil:
		return findSt(lines, strings.ToUpper(id)) != nil
	}
	return slices.ContainsFunc(lines, func(line string) bool { return hasBlockID(line, id) })
}

func uaNumber(id any) int {
	n, _ := idNumber(uaIDRE, id)
	return n
}

// findUA is the action numbered like id (UA and AA share one numbering), or nil.
func findUA(lines []string, id any) *uaEntry {
	head, end, ok := sectionSpan(lines, uaSection)
	number := uaNumber(id)
	if !ok || number == 0 {
		return nil
	}
	entries, _ := uaLayout(lines, head+1, end)
	for _, e := range entries {
		if e.ua.V("id") != nil && uaNumber(e.ua.V("id")) == number {
			return &e
		}
	}
	return nil
}

// openEnd is the position right after the last non-blank line before the 完了 callout (or the section end).
func (n *noteEdit) openEnd() (int, error) {
	head, end, err := n.ensureSection(uaSection)
	if err != nil {
		return 0, err
	}
	if _, callout := uaLayout(n.lines, head+1, end); callout != nil {
		end = callout[0]
	}
	return lastText(n.lines, head+1, end, head) + 1, nil
}
