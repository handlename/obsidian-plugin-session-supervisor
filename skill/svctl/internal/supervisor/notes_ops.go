package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const noteSummaryMax = 80

var (
	knKeyRE      = py.Compile(`[a-z0-9]+(?:-[a-z0-9]+)*`)
	topHeadingRE = py.Compile(`#{1,2}\s`)
	markFenceRE  = py.Compile("^[ \\t>]*(```|~~~)")
	htmlTagRE    = py.Compile(`<(/?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>\n]*)?/?)>`)
)

// objectOf is `v or {}`.
func objectOf(v any) *Obj { return py.Dict(py.Or(v, py.NewObject())) }

// lineText is the text of an op, "" and false when it has none.
func lineText(op *Obj) (string, bool) {
	text, _ := op.V("text").(string)
	return text, !blank(text)
}

func opLog(n *noteEdit, op *Obj) ([]string, error) {
	id := strOf(py.Or(op.V("id"), fmt.Sprintf("sv-log-r%s-%d", py.Str(n.rev), n.index)))
	text, ok := lineText(op)
	if !ok {
		return nil, fail("log needs text")
	}
	if hasBlock(n.lines, id) {
		return nil, nil
	}
	rows := strings.Split(strings.Trim(text, "\n"), "\n")
	rows[0] = "- " + py.Slice(n.now, 0, 10) + " " + py.Slice(n.now, 11, 16) + " " + rows[0] + " ^" + id
	for i := range rows[1:] {
		rows[i+1] = py.RStrip("    " + rows[i+1])
	}
	return []string{id}, n.insertInSection(logSection, rows)
}

func opUAAdd(n *noteEdit, op *Obj) ([]string, error) {
	ua := py.Obj("since", n.now)
	ua.Update(objectOf(op.V("ua")))
	ua.Update(py.Obj("done", nil, "done_rev", nil, "answer", ""))
	if errors := uaErrors(ua); errors != nil {
		return nil, fail("ua_add: %s", py.ReprList(errors))
	}
	req := ua.S("kind") == "req"
	if op.V("reply") != nil && !req {
		return nil, fail("ua_add: only a req item takes a reply")
	}
	options, err := opOptions(op, "ua_add")
	if err != nil {
		return nil, err
	}
	if len(options) > 0 && req {
		return nil, fail("ua_add: only a user action takes options")
	}
	if findUA(n.lines, ua.V("id")) != nil {
		return nil, nil
	}
	block := renderUABlock(ua.Copy("options", py.List(options)))
	// A user action that waits for an answer ends with a blank line and an empty line to type in, besides the blank line
	// that separates the next block.
	if !req && slices.Contains(block, uaThreadHead) {
		block = append(block, "", "")
	}
	pos, err := n.openEnd()
	if err != nil {
		return nil, err
	}
	// It goes after the blank lines that end the last item, which keep the empty line to type in of a waiting item.
	for !strings.HasPrefix(n.lines[pos-1], "## ") && pos < len(n.lines) && blank(n.lines[pos]) {
		pos++
	}
	n.putBlock(pos, block)
	return []string{strings.ToLower(ua.S("id"))}, n.reply(op, ua.V("id"))
}

func opOptions(op *Obj, name string) ([]string, error) {
	items, ok := py.Or(op.V("options"), []any{}).([]any)
	if !ok || slices.ContainsFunc(items, func(o any) bool { return !isLine(o) }) {
		return nil, fail("%s: options must be a list of one-line texts", name)
	}
	options := py.Strings(items)
	for i, o := range options {
		options[i] = py.Strip(o)
	}
	return options, nil
}

// dropMarks is content without unchecked option lines under `#### やりとり`, with one blank line below the heading, blank
// runs collapsed and trailing blank lines removed.
func dropMarks(content []string) []string {
	k := answerAt(content)
	if k < 0 {
		k = len(content) - 1
	}
	out := slices.Clone(content[:k+1])
	if k+1 < len(content) {
		out = append(out, "")
	}
	for _, line := range content[k+1:] {
		if uaOptionOpenRE.Match(line) == nil && (!blank(line) || !blank(out[len(out)-1])) {
			out = append(out, line)
		}
	}
	return out[:lastText(out, 0, len(out), -1)+1]
}

// reply is the agent's reply to a req item numbered in this same op, whose id the supervisor could not name in a ua_answer.
func (n *noteEdit) reply(op *Obj, id any) error {
	if op.V("reply") == nil {
		return nil
	}
	_, err := opUAAnswer(n, py.Obj("id", id, "text", op.V("reply")))
	return err
}

func opUAAck(n *noteEdit, op *Obj) ([]string, error) {
	e := findUA(n.lines, op.At("id"))
	if e == nil {
		n.problem("ua_ack %s: item not found", py.Str(op.V("id")))
		return nil, nil
	}
	if e.done {
		return nil, nil
	}
	tokens := py.Split(uaMetaRE.Match(n.lines[e.meta]).Group(1))
	if !slices.ContainsFunc(tokens, func(t string) bool { return strings.HasPrefix(t, "done=") }) {
		tokens = append(tokens, "done="+py.Str(py.Or(op.V("at"), n.now)), "r"+py.Str(n.rev))
	}
	content := trimBlankLines(dropMarks(n.lines[e.first:e.stop]))
	item := append([]string{"> - " + uaTitle(e.ua) + " <!-- sv " + strings.Join(tokens, " ") + " -->"}, calloutLines(content)...)
	n.lines = slices.Delete(n.lines, e.at, e.stop)
	head, end, _ := sectionSpan(n.lines, uaSection)
	_, callout := uaLayout(n.lines, head+1, end)
	if callout == nil {
		pos, err := n.openEnd()
		if err != nil {
			return nil, err
		}
		n.putBlock(pos, append([]string{"> [!done]- 完了 (1)"}, item...))
		return nil, nil
	}
	n.lines = slices.Insert(n.lines, callout[1], item...)
	count := 0
	for _, line := range n.lines[callout[0]+1 : callout[1]+len(item)] {
		if uaDoneRE.Match(line) != nil {
			count++
		}
	}
	n.lines[callout[0]] = fmt.Sprintf("> [!done]- 完了 (%d)", count)
	return nil, nil
}

func opUAAnswer(n *noteEdit, op *Obj) ([]string, error) {
	e := findUA(n.lines, op.At("id"))
	if e == nil {
		n.problem("ua_answer %s: item not found", py.Str(op.V("id")))
		return nil, nil
	}
	text, ok := lineText(op)
	if !ok {
		return nil, fail("ua_answer needs text")
	}
	kind := e.ua.V("kind")
	who := op.V("from")
	if !py.Truthy(who) {
		who = e.ua.V("assignee")
	}
	if !py.InStrings(who, assignees) {
		return nil, fail("ua_answer: from must be one of %s", py.ReprList(assignees))
	}
	agent := who == "agent"
	options, err := opOptions(op, "ua_answer")
	if err != nil {
		return nil, err
	}
	text = strings.Trim(text, "\n")
	if thread := objects(e.ua.L("thread")); len(thread) > 0 {
		if last := thread[len(thread)-1]; py.Equal(last.V("from"), who) && strings.Contains(last.S("text"), text) {
			return nil, nil
		}
	}
	raw := slices.Clone(n.lines[e.first:e.stop])
	if e.done {
		raw = calloutPlain(raw)
	}
	end := lastText(raw, 0, len(raw), -1) + 1
	content, tail := dropMarks(raw[:end]), raw[end:]
	if answerAt(content) < 0 {
		if len(content) > 0 || !e.done {
			content = append(content, "")
		}
		content = append(content, uaThreadHead)
	}
	content = append(content, "")
	if agent {
		content = append(content, agentLines(text, shortTime(n.now))...)
	} else {
		content = append(content, answerLines(text)...)
	}
	if e.done {
		n.lines = slices.Replace(n.lines, e.first, e.stop, calloutLines(content)...)
		return nil, nil
	}
	if agent {
		content = append(append(content, ""), optionLines(options, kind)...)
		// After the supervisor's message the user writes next: leave a blank line, an empty line to type in and one before
		// the next block.
		tail = []string{"", "", ""}
	} else if len(tail) == 0 && e.stop < len(n.lines) && !blank(n.lines[e.stop]) {
		tail = []string{""}
	}
	n.lines = slices.Replace(n.lines, e.first, e.stop, append(content, tail...)...)
	return nil, nil
}

func opUAAdopt(n *noteEdit, op *Obj) ([]string, error) {
	ua := objectOf(op.V("ua")).Copy("kind", "req")
	if errors := uaErrors(ua); errors != nil {
		return nil, fail("ua_adopt: %s", py.ReprList(errors))
	}
	if findUA(n.lines, ua.V("id")) != nil {
		return nil, nil
	}
	var entries []uaEntry
	if head, end, ok := sectionSpan(n.lines, uaSection); ok {
		entries, _ = uaLayout(n.lines, head+1, end)
	}
	i := slices.IndexFunc(entries, func(e uaEntry) bool {
		return e.ua.V("id") == nil && e.ua.S("description") == ua.S("description")
	})
	if i < 0 {
		n.problem("ua_adopt %s: no unnumbered @agent request %s", ua.S("id"), py.Repr(ua.S("description")))
		return nil, nil
	}
	k := entries[i].at
	block := []string{"### " + uaTitle(ua), "", "<!-- sv req since=" + py.Str(py.Or(ua.V("since"), n.now)) + " -->"}
	if k+1 < len(n.lines) && !blank(n.lines[k+1]) {
		block = append(block, "")
	}
	n.lines = slices.Replace(n.lines, k, k+1, block...)
	return []string{strings.ToLower(ua.S("id"))}, n.reply(op, ua.V("id"))
}

// knowledgeErrors is what is wrong with an entry of `## 知見`, or nil.
func knowledgeErrors(item any) any {
	entry, _ := item.(*Obj)
	key := entry.S("key")
	if knKeyRE.FullMatch(key) == nil || len(key) > 40 {
		return "each knowledge entry needs a key of lowercase letters, digits, and dashes (at most 40 characters)"
	}
	if text, ok := entry.V("text").(string); !ok || strings.Contains(text, "\n") {
		return "knowledge " + key + ": text must be one line (empty to remove the entry)"
	}
	return nil
}

// opKnSet sets the `## 知見` entry `- <text> ^sv-kn-<key>`: it replaces the line that carries the block id, appends it when
// there is none, and removes it when text is empty. Lines without an sv-kn block id are the user's.
func opKnSet(n *noteEdit, op *Obj) ([]string, error) {
	if problem := knowledgeErrors(op); problem != nil {
		return nil, fail("kn_set: %s", problem)
	}
	id, text := "sv-kn-"+op.S("key"), py.Strip(op.S("text"))
	line := "- " + text + " ^" + id
	head, end, _ := sectionSpan(n.lines, knSection)
	for i := head; i < end; i++ {
		if !hasBlockID(n.lines[i], id) {
			continue
		}
		if text != "" {
			n.lines[i] = line
		} else {
			n.lines = slices.Delete(n.lines, i, i+1)
		}
		return nil, nil
	}
	if text == "" {
		return nil, nil
	}
	return []string{id}, n.insertInSection(knSection, []string{line})
}

// opSetBody replaces the body of a section with the text of the op `name`.
func opSetBody(name, section string) func(n *noteEdit, op *Obj) ([]string, error) {
	return func(n *noteEdit, op *Obj) ([]string, error) {
		text, ok := lineText(op)
		if !ok {
			return nil, fail("%s needs text", name)
		}
		body := strings.Split(strings.Trim(text, "\n"), "\n")
		if slices.ContainsFunc(body, func(line string) bool { return topHeadingRE.Match(line) != nil }) {
			return nil, fail("%s: text must not contain # or ## headings", name)
		}
		head, end, err := n.ensureSection(section)
		if err != nil {
			return nil, err
		}
		n.lines = slices.Replace(n.lines, head+1, end, append(append([]string{""}, body...), "")...)
		return nil, nil
	}
}

// noteBodyOps are the ops on the body of a note. Each returns the block ids it added.
var noteBodyOps = map[string]func(n *noteEdit, op *Obj) ([]string, error){
	"log": opLog, "ua_add": opUAAdd, "ua_answer": opUAAnswer, "ua_ack": opUAAck, "ua_adopt": opUAAdopt,
	"art_add": opArtAdd, "art_set": opArtSet, "art_replace_group": opArtReplaceGroup,
	"st_adopt": opStAdopt, "st_add": opStAdd, "st_set": opStSet, "kn_set": opKnSet,
	// Why the supervisor judged the task's work finished, and what has to hold for it to count as finished.
	"report_set": opSetBody("report_set", reportSection), "done_when_set": opSetBody("done_when_set", doneWhenSection),
}

// noteSummary is the summary prop the kanban shows: one line of at most noteSummaryMax characters.
func noteSummary(text any) (string, error) {
	s, _ := text.(string)
	if blank(s) {
		return "", fail("summary needs text")
	}
	line := strings.Join(py.Split(s), " ")
	if py.Len(line) > noteSummaryMax {
		line = py.Slice(line, 0, noteSummaryMax-1) + "…"
	}
	return line, nil
}

// codeSpanEnd is the end of the code span that starts with the backticks at line[i], or -1. Like the greedy (`+) of a
// regex, it tries the whole run of backticks as the mark first and then shorter ones, whose rest belongs to the span.
func codeSpanEnd(line string, i int) int {
	run := i
	for run < len(line) && line[run] == '`' {
		run++
	}
	for mark := run - i; mark > 0; mark-- {
		for j := i + mark + 1; j+mark <= len(line); j++ {
			if line[j] != '`' || line[j-1] == '`' {
				continue
			}
			stop := j
			for stop < len(line) && line[stop] == '`' {
				stop++
			}
			if stop-j == mark {
				return stop
			}
		}
	}
	return -1
}

func escapeLine(line string) string {
	var b strings.Builder
	for i := 0; i < len(line); {
		end := i + 1
		switch line[i] {
		case '`':
			if stop := codeSpanEnd(line, i); stop > 0 {
				end = stop
			}
		case '%':
			for end < len(line) && line[end] == '%' {
				end++
			}
			if end > i+1 {
				b.WriteString("`" + line[i:end] + "`")
				i = end
				continue
			}
		case '<':
			if m := htmlTagRE.Match(line[i:]); m != nil && (i == 0 || line[i-1] != '\\') {
				b.WriteString(`\<` + m.Group(1) + `\>`)
				i += m.End(0)
				continue
			}
		}
		b.WriteString(line[i:end])
		i = end
	}
	return b.String()
}

// escapeCommentMarks wraps each bare `%%` of the texts in v (a string, or lists and objects of them) in backticks, and
// escapes the `<` and `>` of each bare HTML-tag-like text (`<target>`, `</b>`, `<a href="x">`) with backslashes.
// Obsidian hides everything from a `%%` to the next one (to the end of the note when there is none), so a `%%` in a report
// or a log would hide the rest of the note, and it renders a tag-like text as HTML, which hides it or breaks the layout.
// Autolinks (`<https://...>`) and HTML comments are not tags and stay. Code spans and fenced code blocks are left alone,
// which also makes this idempotent.
func escapeCommentMarks(v any) any {
	switch v := v.(type) {
	case *Obj:
		out := py.NewObject()
		for _, k := range v.Keys() {
			out.Set(k, escapeCommentMarks(v.V(k)))
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, item := range v {
			out[i] = escapeCommentMarks(item)
		}
		return out
	case string:
		if !strings.Contains(v, "%%") && !strings.Contains(v, "<") {
			return v
		}
		lines, fenced := strings.Split(v, "\n"), false
		for i, line := range lines {
			if markFenceRE.Match(line) != nil {
				fenced = !fenced
			} else if !fenced {
				lines[i] = escapeLine(line)
			}
		}
		return strings.Join(lines, "\n")
	}
	return v
}

// applyNoteOps applies note ops to a note's text. ops is a list of objects; it stays as it is.
// Re-applying the same ops with the same rev is a no-op: lines are added once per block id, and edits of existing lines
// leave a rev mark (done=<at> r<rev>, "r": <rev>). newIDs are the block ids this call added.
// create writes a note only into empty text; assign_uid sets uid only when the note has none; summary sets the summary
// prop.
func applyNoteOps(text string, ops []any, now string, rev any) (out string, newIDs, problems []string, err error) {
	for index, op := range objects(ops) {
		name := op.V("op")
		switch name {
		case "create":
			if blank(text) {
				text, err = createNote(op, now)
			}
		case "assign_uid":
			props, _, errors := parseFrontmatter(text)
			if errors != nil {
				problems = append(problems, "assign_uid: "+py.ReprList(errors))
			} else if !py.Truthy(props.V("uid")) {
				text, err = setProps(text, py.Obj("uid", op.At("uid")))
			}
		case "summary":
			var summary string
			if summary, err = noteSummary(op.V("text")); err == nil {
				text, err = setProps(text, py.Obj("summary", summary))
			}
		default:
			key, _ := name.(string)
			apply := noteBodyOps[key]
			if apply == nil {
				return "", nil, nil, fail("unknown note op %s", py.ReprV(name))
			}
			head, body := splitNote(text)
			n := &noteEdit{lines: strings.Split(body, "\n"), now: now, rev: rev, index: index}
			var added []string
			added, err = apply(n, escapeCommentMarks(op).(*Obj))
			newIDs, problems = append(newIDs, added...), append(problems, n.problems...)
			text = head + strings.Join(n.lines, "\n")
		}
		if err != nil {
			return "", nil, nil, err
		}
	}
	return text, newIDs, problems, nil
}

func createNote(op *Obj, now string) (string, error) {
	var tags []string
	for _, tag := range py.Items(py.Or(op.V("parent_tags"), []any{})) {
		if s, ok := tag.(string); ok {
			tags = append(tags, s)
		}
	}
	return newNoteText(op.At("uid"), op.At("title"), op.At("kind"), op.At("status"), op.At("assignee"), now,
		escapeCommentMarks(op.V("request")), op.V("parent"), op.V("follows"), escapeCommentMarks(op.V("original")),
		op.V("proposed_by"), op.V("parent_title"), tags)
}
