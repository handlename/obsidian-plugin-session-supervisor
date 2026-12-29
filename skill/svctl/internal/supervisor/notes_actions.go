package supervisor

import (
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	quoteHead = "> [!quote]- 依頼の原文"
	// The thread of an action is under this heading: the supervisor's messages are `> [!sv-agent] <time>` callouts, the
	// user's are the plain text between them.
	uaThreadHead = "#### やりとり"
	// The option the supervisor puts under every item that waits for the user; checking it is the user's explicit "done".
	uaDoneOption = "完了にする"
	calloutMark  = ">     "
)

var (
	uaKinds     = []string{"ask", "auto", "req"}
	uaDetectors = []string{"worker_report", "worker_started", "archived_observed", "approval_cleared", "pr_closed",
		"review_state", "start_possible", "manager_report", "foreign_session_gone", "children_closed", "task_done", "pr_ready"}
	uaMetaKeys        = []string{"rule", "url", "since"}
	uaAnswerDetectors = []string{"worker_report", "pr_closed", "manager_report"}

	uaHeadRE       = py.Compile(`^### \[((?:UA|AA)-\d+)\] @(?:user|agent) (.+?)[ \t]*$`)
	uaReqRE        = py.Compile(`^### @agent (.+?)[ \t]*$`)
	uaMetaRE       = py.Compile(`^<!-- sv (.*?) -->[ \t]*$`)
	uaDoneRE       = py.Compile(`^> - \[((?:UA|AA)-\d+)\] @(?:user|agent) (.*?) <!-- sv (.*?) -->[ \t]*$`)
	uaCalloutRE    = py.Compile(`^> \[!done\]- 完了 \((\d+)\)[ \t]*$`)
	uaAnswerRE     = py.Compile(`^#### やりとり[ \t]*$`)
	uaAgentRE      = py.Compile(`^> \[!sv-agent\][ \t]*(.*?)[ \t]*$`)
	uaOptionOpenRE = py.Compile(`^[ \t]*[-*+] \[ \] `)
	uaDoneMarkRE   = py.Compile(`^[ \t]*[-*+] \[[xX]\] ` + uaDoneOption + `[ \t]*$`)
	revTokenRE     = py.Compile(`r\d+`)
	itemHeadingRE  = py.Compile(`^#{1,3} `)
	quotedBlankRE  = py.Compile(`>[ \t]*`)
	spaceRE        = py.Compile(`\s`)
)

func uaMeta(meta string) *Obj {
	ua := py.Obj("kind", nil, "detector", nil, "answer_required", false, "since", nil, "rule", nil, "url", nil,
		"done", nil, "done_rev", nil)
	for _, token := range py.Split(meta) {
		key, value, pair := strings.Cut(token, "=")
		switch {
		case token == "ask" || token == "req":
			ua.Set("kind", token)
		case pair && key == "auto":
			ua.Set("kind", "auto")
			ua.Set("detector", value)
		case token == "answer":
			ua.Set("answer_required", true)
		case revTokenRE.FullMatch(token) != nil:
			ua.Set("done_rev", decimal(token[1:]))
		case pair && (key == "done" || slices.Contains(uaMetaKeys, key)):
			ua.Set(key, value)
		}
	}
	return ua
}

// decimal is int() of decimal digits of any script.
func decimal(s string) any {
	if digits := strings.TrimLeft(asciiDigits(s), "0"); digits != "" {
		return py.Int(digits)
	}
	return py.Int("0")
}

func quote(text string) []string {
	lines := strings.Split(text, "\n")
	for i, line := range lines {
		if blank(line) {
			lines[i] = ">"
		} else {
			lines[i] = "> " + line
		}
	}
	return lines
}

// unquote removes one quote level from lines that all start with `>`.
func unquote(lines []string) []string {
	out := make([]string, len(lines))
	for i, line := range lines {
		out[i] = strings.TrimPrefix(line[1:], " ")
	}
	return out
}

func isQuoted(line string) bool { return strings.HasPrefix(line, ">") }

func trimBlankLines(lines []string) []string {
	for len(lines) > 0 && blank(lines[len(lines)-1]) {
		lines = lines[:len(lines)-1]
	}
	for len(lines) > 0 && blank(lines[0]) {
		lines = lines[1:]
	}
	return lines
}

// quotedText is the text of a body or an answer: one quote level is removed from each blank-line separated run whose
// lines are all quoted, so a quoted text followed by a plain link or a later answer reads back as written.
func quotedText(lines []string) string {
	var out, run []string
	for _, line := range append(slices.Clone(lines), "") {
		if !blank(line) {
			run = append(run, line)
			continue
		}
		if !slices.ContainsFunc(run, func(r string) bool { return !isQuoted(r) }) {
			run = unquote(run)
		}
		out = append(append(out, run...), "")
		run = nil
	}
	return strings.Join(trimBlankLines(out), "\n")
}

// answerAt is the index of the `#### やりとり` line in an item's content lines (fenced lines do not count), or -1.
func answerAt(content []string) int {
	return slices.IndexFunc(locations.StripIgnored(content), func(line string) bool { return uaAnswerRE.Match(line) != nil })
}

func calloutPlain(lines []string) []string {
	out := make([]string, len(lines))
	for i, line := range lines {
		if plain, ok := strings.CutPrefix(line, calloutMark); ok {
			out[i] = plain
		}
	}
	return out
}

// markEnd is the end of the callout or mark that starts at content[k]: it runs while the lines are quoted.
func markEnd(content []string, k int) int {
	j := k + 1
	for j < len(content) && isQuoted(content[j]) {
		j++
	}
	return j
}

// threadOf is the messages {from, text, at} of the lines under `#### やりとり`. Plain text is the user's;
// `> [!sv-agent]` callouts are the supervisor's. Unchecked option lines (`- [ ] ...`) are not text.
func threadOf(content []string) []any {
	messages, plain := []any{}, []string{}
	flush := func() {
		if text := quotedText(plain); text != "" {
			messages = append(messages, py.Obj("from", "user", "text", text, "at", nil))
		}
		plain = nil
	}
	for k := 0; k < len(content); {
		m := uaAgentRE.Match(content[k])
		if m == nil {
			if uaOptionOpenRE.Match(content[k]) == nil {
				plain = append(plain, content[k])
			}
			k++
			continue
		}
		j := markEnd(content, k)
		flush()
		text := strings.Trim(strings.Join(unquote(content[k+1:j]), "\n"), "\n")
		messages = append(messages, py.Obj("from", "agent", "text", text, "at", py.Or(m.Group(1), nil)))
		k = j
	}
	flush()
	return messages
}

// pendingText is the user's text after the supervisor's last message: the answer of a user action, the follow-up of an
// agent action (which needs a reply of the supervisor first).
func pendingText(thread []any, req bool) string {
	last := -1
	texts := make([]string, len(thread))
	for i, m := range objects(thread) {
		texts[i] = m.S("text")
		if m.S("from") == "agent" {
			last = i
		}
	}
	if req && last < 0 {
		return ""
	}
	return strings.Join(texts[last+1:], "\n\n")
}

// bodyOf is the body text of an action: the `[!sv-agent]` callout of a user action (0.65.2 and later) without its title,
// or a plain quote (older notes, agent actions) with one quote level removed.
func bodyOf(lines []string) string {
	i := slices.IndexFunc(lines, func(line string) bool { return !blank(line) })
	if i < 0 || uaAgentRE.Match(lines[i]) == nil {
		return quotedText(lines)
	}
	j := markEnd(lines, i)
	body := strings.Trim(strings.Join(unquote(lines[i+1:j]), "\n"), "\n")
	if rest := quotedText(lines[j:]); rest != "" {
		body += "\n\n" + rest
	}
	return body
}

func uaFull(meta *Obj, id any, description string, content []string) *Obj {
	req := py.Equal(meta.V("kind"), "req")
	thread, body := []any{}, content
	if k := answerAt(content); k >= 0 {
		thread, body = threadOf(content[k+1:]), content[:k]
	}
	assignee, answer := "user", pendingText(thread, req)
	if req {
		assignee = "agent"
	}
	marked := slices.ContainsFunc(strings.Split(answer, "\n"), func(line string) bool { return uaDoneMarkRE.Match(line) != nil })
	ua := py.Obj("id", id, "assignee", assignee, "description", description)
	ua.Update(meta)
	ua.Update(py.Obj("body", bodyOf(body), "answer", answer, "done_marked", marked, "thread", thread))
	return ua
}

// stripFrom is the lines with ignored parts blanked from start to end, at the indexes of lines.
func stripFrom(lines []string, start, end int) []string {
	return append(make([]string, start, end), locations.StripIgnored(lines[start:end])...)
}

// restoreDisplacedMeta moves the `<!-- sv -->` line of an open item back under its heading when the user typed text
// (often a `### @agent` request) between the blank line after the heading and the sv line: otherwise the item reads as
// the user's text, is never acked, and adoption of the request carries the line away. It searches up to the next numbered
// item or the 完了 callout, and keeps the length of lines.
func restoreDisplacedMeta(lines []string, start, end int) {
	stripped := stripFrom(lines, start, end)
	var heads []int
	for k := start; k < end; k++ {
		if itemHeadingRE.Match(stripped[k]) != nil || uaCalloutRE.Match(stripped[k]) != nil {
			heads = append(heads, k)
		}
	}
	for n, k := range slices.Backward(heads) {
		if uaHeadRE.Match(stripped[k]) == nil || k+2 >= end || !blank(lines[k+1]) || uaMetaRE.Match(lines[k+2]) != nil {
			continue
		}
		limit := end
		for _, h := range heads[n+1:] {
			if uaHeadRE.Match(stripped[h]) != nil || uaCalloutRE.Match(stripped[h]) != nil {
				limit = h
				break
			}
		}
		for j := k + 2; j < limit; j++ {
			if meta := lines[j]; uaMetaRE.Match(meta) != nil {
				copy(lines[k+3:j+1], lines[k+2:j])
				lines[k+2] = meta
				break
			}
		}
	}
}

// uaEntry is an action in the lines of a note: at is the heading or callout item line, meta the `<!-- sv -->` line of an
// open numbered item, lines[first:stop] the content.
type uaEntry struct {
	ua                    *Obj
	at, meta, first, stop int
	done                  bool
}

// uaLayout reads the action section lines[start:end]. callout is the head and end of the 完了 callout, or nil. An open
// item runs to the next H1-H3 heading or the callout; headings inside fenced blocks do not count. lines is repaired in
// place first (restoreDisplacedMeta), so an op that writes it back keeps the repair.
func uaLayout(lines []string, start, end int) (entries []uaEntry, callout *[2]int) {
	restoreDisplacedMeta(lines, start, end)
	stripped := stripFrom(lines, start, end)
	// A quoted `[!done]- 完了 (N)` line of outside text is not the callout: the real one starts with an item.
	for k := start; k < end-1 && callout == nil; k++ {
		if uaCalloutRE.Match(stripped[k]) != nil && uaDoneRE.Match(lines[k+1]) != nil {
			callout = &[2]int{k, k + 1}
			for callout[1] < end && isQuoted(lines[callout[1]]) {
				callout[1]++
			}
		}
	}
	// Items are read above the callout and, for requests the user appended at the end, below it.
	parts := [][2]int{{start, end}}
	if callout != nil {
		parts = [][2]int{{start, callout[0]}, {callout[1], end}}
	}
	for _, part := range parts {
		var heads []int
		for k := part[0]; k < part[1]; k++ {
			if itemHeadingRE.Match(stripped[k]) != nil {
				heads = append(heads, k)
			}
		}
		for n, k := range heads {
			stop := part[1]
			if n+1 < len(heads) {
				stop = heads[n+1]
			}
			var meta *py.M
			if k+2 < stop && blank(lines[k+1]) {
				meta = uaMetaRE.Match(lines[k+2])
			}
			if m := uaHeadRE.Match(stripped[k]); m != nil && meta != nil {
				if ua := uaMeta(meta.Group(1)); ua.V("kind") != nil {
					full := uaFull(ua, m.Group(1), m.Group(2), lines[k+3:stop])
					entries = append(entries, uaEntry{full, k, k + 2, k + 3, stop, false})
				}
			} else if req := uaReqRE.Match(stripped[k]); req != nil && meta == nil {
				full := uaFull(uaMeta("req"), nil, req.Group(1), lines[k+1:stop])
				entries = append(entries, uaEntry{full, k, -1, k + 1, stop, false})
			}
		}
	}
	if callout == nil {
		return entries, nil
	}
	for k := callout[0] + 1; k < callout[1]; {
		m := uaDoneRE.Match(lines[k])
		if m == nil || uaMeta(m.Group(3)).V("kind") == nil {
			k++
			continue
		}
		// Content lines are `>     ` lines; a bare `>` counts only when one follows it.
		last := k
		for j := k + 1; j < callout[1]; j++ {
			if strings.HasPrefix(lines[j], calloutMark) {
				last = j
			} else if quotedBlankRE.FullMatch(lines[j]) == nil {
				break
			}
		}
		full := uaFull(uaMeta(m.Group(3)), m.Group(1), m.Group(2), calloutPlain(lines[k+1:last+1]))
		entries = append(entries, uaEntry{full, k, -1, k + 1, last + 1, true})
		k = last + 1
	}
	return entries, callout
}

// parseUserActions is the action items of a `## アクション` section: open `### [UA|AA-NNNN] @user|@agent` headings with a
// `<!-- sv ... -->` line, unnumbered `### @agent` requests (id nil, kind req), then the items of the 完了 callout. Anything
// else is the user's and is skipped. body and answer are read with one quote level removed.
func parseUserActions(section any) []any {
	lines := strings.Split(textOf(section), "\n")
	entries, _ := uaLayout(lines, 0, len(lines))
	out := []any{}
	for _, e := range entries {
		out = append(out, e.ua)
	}
	return out
}

// uaOpen reports an action without a done mark.
func uaOpen(ua *Obj) bool { return !py.Truthy(ua.V("done")) }

func uaTokens(ua *Obj) string {
	kind := strOf(ua.At("kind"))
	if kind == "auto" {
		kind = "auto=" + py.Str(ua.At("detector"))
	}
	meta := []string{kind}
	if py.Truthy(ua.V("answer_required")) {
		meta = append(meta, "answer")
	}
	for _, key := range uaMetaKeys {
		if py.Truthy(ua.V(key)) {
			meta = append(meta, key+"="+py.Str(ua.V(key)))
		}
	}
	return strings.Join(meta, " ")
}

func uaTitle(ua *Obj) string {
	who := "user"
	if py.Equal(ua.At("kind"), "req") {
		who = "agent"
	}
	return "[" + py.Str(ua.At("id")) + "] @" + who + " " + py.Str(ua.At("description"))
}

func answerLines(text string) []string {
	text = strings.Trim(text, "\n")
	block := slices.ContainsFunc([]string{"#", ">", "```", "~~~"}, func(mark string) bool { return strings.HasPrefix(py.LStrip(text), mark) })
	if strings.Contains(text, "\n") || block {
		return quote(text)
	}
	return []string{text}
}

// agentLines is a `[!sv-agent]` callout, closed by an empty `>` line, so text typed right below it stays outside (lazy
// continuation).
func agentLines(text string, at any) []string {
	head := "> [!sv-agent]"
	if py.Truthy(at) {
		head += " " + py.Str(at)
	}
	return append(append([]string{head}, quote(strings.Trim(text, "\n"))...), ">")
}

// shortTime is the date and the minute of an ISO time, nil without one.
func shortTime(at any) any {
	s, _ := at.(string)
	if py.Len(s) < 16 {
		return nil
	}
	return py.Slice(s, 0, 10) + " " + py.Slice(s, 11, 16)
}

func uaContent(ua *Obj) []string {
	// The supervisor's body of a user action is its first message, a callout like its replies; the body of an agent action
	// is the user's request, quoted.
	var lines []string
	req := py.Equal(ua.At("kind"), "req")
	if body := ua.V("body"); py.Truthy(body) {
		if req {
			lines = quote(strOf(body))
		} else {
			lines = agentLines(strOf(body), shortTime(ua.V("since")))
		}
		lines = append(lines, "")
	}
	thread := objects(py.Items(py.Or(ua.V("thread"), []any{})))
	if len(thread) > 0 || py.Equal(ua.V("kind"), "ask") || py.InStrings(ua.V("detector"), uaAnswerDetectors) {
		lines = append(lines, uaThreadHead)
		waiting := !req
		for _, m := range thread {
			lines = append(lines, "")
			if waiting = py.Equal(m.At("from"), "agent"); waiting {
				lines = append(lines, agentLines(strOf(m.At("text")), m.At("at"))...)
			} else {
				lines = append(lines, answerLines(strOf(m.At("text")))...)
			}
		}
		if waiting {
			lines = append(append(lines, ""), optionLines(py.Strings(py.Or(ua.V("options"), []any{})), ua.V("kind"))...)
		}
	}
	if len(lines) > 0 && lines[len(lines)-1] == "" {
		lines = lines[:len(lines)-1]
	}
	return lines
}

func calloutLines(content []string) []string {
	out := make([]string, len(content))
	for i, line := range content {
		if blank(line) {
			out[i] = ">"
		} else {
			out[i] = calloutMark + line
		}
	}
	return out
}

// renderUABlock is the lines of an open action: heading, metadata, a blank line, the quoted body and the
// `#### やりとり` thread.
func renderUABlock(ua *Obj) []string {
	block := []string{"### " + uaTitle(ua), "", "<!-- sv " + uaTokens(ua) + " -->"}
	if content := uaContent(ua); len(content) > 0 {
		block = append(append(block, ""), content...)
	}
	return block
}

func uaErrors(ua *Obj) []string {
	var errors []string
	bad := func(parts ...string) { errors = append(errors, strings.Join(parts, "")) }
	id, _ := ua.V("id").(string)
	validID := uaIDRE.Match(id) != nil
	if !validID {
		bad("invalid user action id ", py.ReprV(ua.V("id")))
	}
	kind, _ := ua.V("kind").(string)
	detector := ua.V("detector")
	prefix := "UA"
	if kind == "req" {
		prefix = "AA"
	}
	switch {
	case !slices.Contains(uaKinds, kind):
		bad("user action kind must be one of ", py.ReprList(uaKinds))
	case (kind == "auto") != py.InStrings(detector, uaDetectors) || kind == "req" && py.Truthy(detector):
		bad("auto needs a detector in ", py.ReprList(uaDetectors), ", got ", py.ReprV(detector))
	case validID && id[:2] != prefix:
		bad(id, ": a ", kind, " action takes the ", prefix, "- prefix")
	}
	if description, _ := ua.V("description").(string); blank(description) || strings.Contains(description, "\n") {
		bad("user action description must be one non-empty line")
	}
	if _, ok := ua.V("body").(string); !ok && ua.V("body") != nil {
		bad("user action body must be a string")
	}
	for _, key := range uaMetaKeys {
		if py.Truthy(ua.V(key)) && spaceRE.Test(py.Str(ua.V(key))) {
			bad(key, " must not contain spaces")
		}
	}
	return errors
}

// optionLines is the unchecked option lines under an item that waits for the user: the options of a user action, then the
// done option.
func optionLines(options []string, kind any) []string {
	var out []string
	for _, o := range options {
		if !py.Equal(kind, "req") && o != uaDoneOption {
			out = append(out, "- [ ] "+o)
		}
	}
	return append(out, "- [ ] "+uaDoneOption)
}
