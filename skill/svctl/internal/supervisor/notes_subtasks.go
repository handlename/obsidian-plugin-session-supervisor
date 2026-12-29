package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	// A subtask is a top-level checklist line of `## サブタスク`: `- [ ] [ST-NNNN] @agent|@user text (w-NNNN sha)`. The id,
	// the assignee and the trailing worker mark are optional; the supervisor writes the id and the mark.
	stLineRE = py.Compile(`^- \[([ xX])\] (?:\[(ST-\d+)\] )?(?:@(agent|user)(?: |$))?(.*?)` +
		`(?: \((w-\d+)(?: ([0-9a-f]{7,40}))?\))?[ \t]*$`)
	workerIDRE = py.Compile(`w-\d+`)
	hexSHARE   = py.Compile(`[0-9a-f]{7,40}`)
)

func stMatch(line string) *py.M {
	if m := stLineRE.Match(line); m != nil && !blank(m.Group(4)) {
		return m
	}
	return nil
}

func stItem(m *py.M) *Obj {
	return py.Obj("id", m.V(2), "done", m.Group(1) != " ", "assignee", py.Or(m.V(3), "agent"), "text", py.Strip(m.Group(4)),
		"worker", m.V(5), "commit", m.V(6))
}

// parseSubtasks is the subtasks of a `## サブタスク` section in line order: {id, done, assignee, text, worker, commit}. id
// is nil for a line the supervisor has not numbered yet, and a line without @ is the agent's. Indented lines, fenced
// blocks and comments are the user's notes.
func parseSubtasks(section any) []any {
	out := []any{}
	for _, line := range locations.StripIgnored(strings.Split(textOf(section), "\n")) {
		if m := stMatch(line); m != nil {
			out = append(out, stItem(m))
		}
	}
	return out
}

// subtaskProgress is the subtasks prop of a note (checked/all, e.g. 2/5), or nil when its `## サブタスク` has no checklist
// line.
func subtaskProgress(text string) any {
	_, body, _ := parseFrontmatter(text)
	subtasks := parseSubtasks(parseSections(body).V(stSection))
	if len(subtasks) == 0 {
		return nil
	}
	done := 0
	for _, st := range objects(subtasks) {
		if py.Truthy(st.V("done")) {
			done++
		}
	}
	return fmt.Sprintf("%d/%d", done, len(subtasks))
}

// stLine is a subtask line of a note.
type stLine struct {
	at int
	m  *py.M
}

func stLines(lines []string) []stLine {
	head, end, ok := sectionSpan(lines, stSection)
	if !ok {
		return nil
	}
	var out []stLine
	for k, line := range locations.StripIgnored(lines[head+1 : end]) {
		if m := stMatch(line); m != nil {
			out = append(out, stLine{head + 1 + k, m})
		}
	}
	return out
}

func findSt(lines []string, id any) *stLine {
	for _, st := range stLines(lines) {
		if py.Equal(st.m.V(2), id) {
			return &st
		}
	}
	return nil
}

func renderSt(done bool, id, who any, text string, worker, commit any) string {
	box, mark := " ", ""
	if done {
		box = "x"
	}
	if py.Truthy(who) {
		text = "@" + py.Str(who) + " " + text
	}
	if py.Truthy(worker) {
		mark = " (" + py.Str(worker)
		if py.Truthy(commit) {
			mark += " " + py.Str(commit)
		}
		mark += ")"
	}
	return "- [" + box + "] [" + py.Str(id) + "] " + text + mark
}

// isLine reports a string of one non-empty line.
func isLine(v any) bool {
	s, ok := v.(string)
	return ok && !blank(s) && !strings.Contains(s, "\n")
}

func isStID(v any) bool {
	s, ok := v.(string)
	return ok && stIDRE.Match(s) != nil
}

func stErrors(name string, st *Obj, needsText bool) error {
	var errors []string
	bad := func(format string, a ...any) { errors = append(errors, fmt.Sprintf(format, a...)) }
	if !isStID(st.V("id")) {
		bad("invalid subtask id %s", py.ReprV(st.V("id")))
	}
	if needsText && !isLine(st.V("text")) {
		bad("subtask text must be one non-empty line")
	}
	if who := st.V("assignee"); who != nil && !py.InStrings(who, assignees) {
		bad("subtask assignee must be one of %s", py.ReprList(assignees))
	}
	if worker := st.V("worker"); worker != nil && workerIDRE.FullMatch(py.Str(worker)) == nil {
		bad("invalid worker %s", py.ReprV(worker))
	}
	if commit := st.V("commit"); commit != nil && hexSHARE.FullMatch(py.Str(commit)) == nil {
		bad("commit must be a hex sha, got %s", py.ReprV(commit))
	}
	if errors != nil {
		return fail("%s: %s", name, py.ReprList(errors))
	}
	return nil
}

func opStAdopt(n *noteEdit, op *Obj) ([]string, error) {
	st := objectOf(op.V("st"))
	if err := stErrors("st_adopt", st, true); err != nil {
		return nil, err
	}
	if findSt(n.lines, st.V("id")) != nil {
		return nil, nil
	}
	for _, found := range stLines(n.lines) {
		if !found.m.Has(2) && py.Strip(found.m.Group(4)) == py.Strip(st.S("text")) {
			line := n.lines[found.at]
			box := len("- [ ] ")
			n.lines[found.at] = line[:box] + "[" + st.S("id") + "] " + line[box:]
			return []string{strings.ToLower(st.S("id"))}, nil
		}
	}
	n.problem("st_adopt %s: no unnumbered subtask %s", st.S("id"), py.Repr(st.S("text")))
	return nil, nil
}

func opStAdd(n *noteEdit, op *Obj) ([]string, error) {
	st := objectOf(op.V("st"))
	if err := stErrors("st_add", st, true); err != nil {
		return nil, err
	}
	if findSt(n.lines, st.V("id")) != nil {
		return nil, nil
	}
	if py.Truthy(st.V("commit")) && !py.Truthy(st.V("worker")) {
		return nil, fail("st_add %s: a commit needs the worker that made it", st.S("id"))
	}
	line := renderSt(py.Truthy(st.V("done")), st.V("id"), st.V("assignee"), py.Strip(st.S("text")), st.V("worker"), st.V("commit"))
	if err := n.insertInSection(stSection, []string{line}); err != nil {
		return nil, err
	}
	return []string{strings.ToLower(st.S("id"))}, nil
}

// opStSet sets the given fields of a subtask line: done (the checkbox), assignee, worker and commit (the trailing mark;
// worker null removes it). Fields left out keep their value, so the op can be applied again.
func opStSet(n *noteEdit, op *Obj) ([]string, error) {
	if err := stErrors("st_set", op, false); err != nil {
		return nil, err
	}
	found := findSt(n.lines, op.V("id"))
	if found == nil {
		n.problem("st_set %s: subtask not found", op.S("id"))
		return nil, nil
	}
	cur := stItem(found.m)
	worker := getOr(op, "worker", cur.V("worker"))
	commit := op.V("commit")
	if !op.Has("commit") && py.Equal(worker, cur.V("worker")) {
		commit = cur.V("commit")
	}
	if py.Truthy(commit) && !py.Truthy(worker) {
		return nil, fail("st_set %s: a commit needs the worker that made it", op.S("id"))
	}
	n.lines[found.at] = renderSt(py.Truthy(getOr(op, "done", cur.V("done"))), op.V("id"), py.Or(op.V("assignee"), found.m.V(3)),
		cur.S("text"), worker, commit)
	return nil, nil
}

// linkToSubtasks lists each item with an `st` as a child line `  - <link>` of that subtask line, once.
func (n *noteEdit) linkToSubtasks(items []any) {
	for _, item := range objects(items) {
		if !py.Truthy(item.V("st")) {
			continue
		}
		found := findSt(n.lines, item.V("st"))
		if found == nil {
			n.problem("artifact %s: subtask %s not found", py.Str(item.V("n")), py.Str(item.V("st")))
			continue
		}
		child := "  - " + artShown(item)
		end := childrenEnd(n.lines, found.at, len(n.lines))
		if !slices.Contains(n.lines[found.at+1:end], child) {
			n.lines = slices.Insert(n.lines, end, child)
		}
	}
}
