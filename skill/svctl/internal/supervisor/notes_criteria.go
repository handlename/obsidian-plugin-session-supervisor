package supervisor

import (
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	sectionRE    = py.Compile(`^## (.+)$`)
	listMarkRE   = py.Compile(`(?:(?:[-*+]|\d+[.)]|\[[ xX]\])\s+)+`)
	anyHeadingRE = py.Compile(`#{1,6}\s`)
	ellipsisRE   = py.Compile(`…|\.\.\.`)
)

// parseSections is {title: text} for every `## title` of a note body (first occurrence wins). A section runs to the next
// H1/H2; headings inside fenced blocks and comments do not count.
func parseSections(body string) *Obj {
	lines := strings.Split(body, "\n")
	stripped := locations.StripIgnored(lines)
	sections := py.NewObject()
	for i, line := range stripped {
		if m := sectionRE.Match(py.RStrip(line)); m != nil && !sections.Has(py.Strip(m.Group(1))) {
			sections.Set(py.Strip(m.Group(1)), strings.Join(lines[i+1:sectionEnd(stripped, i)], "\n"))
		}
	}
	return sections
}

// doneCriteria is the criteria of a `## 完了条件` body: every list item of any level (with its indented continuation
// lines) and every other line, except headings, fenced blocks, comments, and lines without a word.
func doneCriteria(body any) []string {
	var items []string
	inItem := false
	for _, line := range locations.StripIgnored(strings.Split(textOf(body), "\n")) {
		text := py.Strip(line)
		if text == "" {
			continue
		}
		mark := listMarkRE.Match(text)
		switch {
		case anyHeadingRE.Match(text) != nil:
			inItem = false
		case mark != nil:
			items = append(items, text[mark.End(0):])
			inItem = true
		case inItem && strings.IndexFunc(line, py.IsSpace) == 0:
			items[len(items)-1] += " " + text
		default:
			items = append(items, text)
			inItem = false
		}
	}
	return slices.DeleteFunc(items, func(item string) bool { return !strings.ContainsFunc(item, py.IsWord) })
}

func squeeze(text string) string { return strings.Join(py.Split(py.NFKC(text)), "") }

// criterionKey is what two spellings of one criterion share: the list mark, the line breaks, the spaces, and full-width
// or half-width forms do not count.
func criterionKey(text string) string {
	if joined := strings.Join(doneCriteria(text), " "); joined != "" {
		return squeeze(joined)
	}
	return squeeze(text)
}

// criteriaNotIn is the done criteria that a completion report does not name. The longest are looked up first and each uses
// up its place, so that a criterion inside the text of another one does not count as named.
func criteriaNotIn(doneWhen, text any) []string {
	rest := squeeze(strOf(text))
	criteria := doneCriteria(doneWhen)
	byLength := slices.Clone(criteria)
	slices.SortStableFunc(byLength, func(a, b string) int { return py.Len(b) - py.Len(a) })
	lacking := map[string]bool{}
	for _, c := range byLength {
		if key := criterionKey(c); strings.Contains(rest, key) {
			rest = strings.Replace(rest, key, "\n", 1)
		} else {
			lacking[c] = true
		}
	}
	return slices.DeleteFunc(criteria, func(c string) bool { return !lacking[c] })
}

// pushOnly reports a worker whose current work is only a push: its title is `push <branch>`, the branch possibly
// shortened (references/intake-launch.md 6.2.2).
func pushOnly(worker *Obj) bool {
	if worker.V("delivery") != any("push_pr") {
		return false
	}
	title, branch := textOf(worker.V("title")), worker.V("branch")
	name, ok := strings.CutPrefix(title, "push ")
	if !ok || !py.Truthy(branch) {
		return false
	}
	name = py.Strip(name)
	cuts := ellipsisRE.FindAll(name)
	// Without an ellipsis, only a title near the limit of 52 characters can be a cut one.
	if len(cuts) == 0 {
		return py.Equal(name, branch) || py.Len(title) >= 40 && strings.HasPrefix(strOf(branch), name)
	}
	head, tail := name[:cuts[0].Start(0)], name[cuts[len(cuts)-1].End(0):]
	return head+tail != "" && strings.HasPrefix(strOf(branch), py.Strip(head)) && strings.HasSuffix(strOf(branch), py.Strip(tail))
}

// resultSettled reports that the worker's latest `done` was verified: it is finished, kept, or in the review of its
// project manager.
func resultSettled(task, worker *Obj) bool {
	if finished(worker) || py.In(worker.V("id"), py.Items(getOr(task, "kept", []any{}))...) {
		return true
	}
	review := objectOf(worker.V("review"))
	return py.In(review.V("state"), "requested", "approved") &&
		py.Equal(review.V("message_ref"), objectOf(worker.V("last_report")).V("message_ref"))
}

// criteriaCheck compares `criteria` of a parsed `done` with the note's current `## 完了条件`. It gives nil when there is
// nothing to check: another status, a task without done criteria, or a push-only worker. failures: the failed checks.
// left_out: criteria the report omits while another worker or a later subtask of the task can still settle them (no
// failure yet). unmatched: reported criteria that the note does not have (now).
func criteriaCheck(doneWhen any, report, task, worker *Obj, workers []any, subtasks []any) *Obj {
	wanted := py.NewObject()
	for _, c := range doneCriteria(doneWhen) {
		wanted.Set(criterionKey(c), c)
	}
	if !py.Equal(report.At("status"), "done") || wanted.Len() == 0 || pushOnly(worker) {
		return nil
	}
	failures, unmatched, missing := []any{}, []any{}, []any{}
	seen := map[string]bool{}
	for _, item := range py.Items(getOr(report, "criteria", []any{})) {
		entry := py.Dict(item)
		text, isText := entry.V("text").(string)
		key := ""
		if isText {
			key = criterionKey(text)
		}
		if !isText || !wanted.Has(key) {
			unmatched = append(unmatched, entry.V("text"))
			continue
		}
		seen[key] = true
		if problem := criterionProblem(entry); py.Truthy(problem) {
			failures = append(failures, "done criterion "+py.Str(problem)+": "+wanted.S(key))
		}
	}
	others, settled := 0, 0
	for _, w := range objects(workers) {
		if !py.Equal(w.V("task_id"), task.V("id")) || py.Equal(w.V("id"), worker.V("id")) || py.Truthy(w.V("replaced_by")) {
			continue
		}
		others++
		// A worker that now only pushes was verified before: its criteria count, and it settles no further one.
		if !pushOnly(w) && !resultSettled(task, w) {
			continue
		}
		settled++
		last := objectOf(w.V("last_report"))
		for _, c := range py.Items(getOr(last, "criteria", []any{})) {
			seen[criterionKey(strOf(py.Dict(c).At("text")))] = true
		}
	}
	// The note still shows the steps of the worker's own plan open that this report finishes.
	steps := map[string]bool{}
	for _, p := range objects(py.Items(getOr(report, "subtasks_plan", []any{}))) {
		if py.Truthy(p.V("done")) {
			steps[py.Strip(strOf(p.At("text")))] = true
		}
	}
	done := getOr(report, "subtasks_done", []any{})
	more := settled < others || py.Truthy(done) && slices.ContainsFunc(subtasks, func(item any) bool {
		s := py.Dict(item)
		return py.Equal(s.At("assignee"), "agent") && !py.Truthy(s.At("done")) && !py.In(s.At("id"), py.Items(done)...) &&
			!steps[strOf(s.At("text"))]
	})
	for _, key := range wanted.Keys() {
		if !seen[key] {
			missing = append(missing, wanted.V(key))
		}
	}
	if !more {
		for _, text := range missing {
			failures = append(failures, "done criterion is not reported in `criteria`: "+text.(string))
		}
		missing = []any{}
	}
	return py.Obj("failures", failures, "left_out", missing, "unmatched", unmatched)
}
