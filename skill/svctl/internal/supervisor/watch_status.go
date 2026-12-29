package supervisor

import (
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// PR status tracking (references/queues-batches-prs.md 6.18): the status sv-watch reads (fetchPRs), kept on the pr row as `status`.
var (
	prReadyAsk        = map[string]string{"ja": "PR がマージ可能です: {labels}", "en": "PRs are ready to merge: {labels}"}
	prStatusMessageRE = py.Compile(`pr-status: (T-\d+) (\S+) state=(\w+) review=(\w+) ci=(\w+) ready=(yes|no)(?: title=(.+))?`)
)

func sectionsOf(text string) *Obj {
	_, body, _ := parseFrontmatter(text)
	return parseSections(body)
}

// sectionText is sections.get(name, "").
func sectionText(sections *Obj, name string) any {
	if sections.Has(name) {
		return sections.V(name)
	}
	return ""
}

// prRows are the pr rows of a note's `## 成果物` with a GitHub PR url.
func prRows(text string) []*Obj {
	items, _ := parseArtifacts(sectionText(sectionsOf(text), artSection))
	return slices.DeleteFunc(objects(items), func(i *Obj) bool { return i.S("kind") != "pr" || prURLRE.Match(i.S("url")) == nil })
}

func yesNo(v any) string {
	if py.Truthy(v) {
		return "yes"
	}
	return "no"
}

func prStatusMessage(taskID any, url string, status *Obj, title any) string {
	out := "pr-status: " + py.Str(taskID) + " " + url
	for _, k := range prStatusFields {
		out += " " + k + "=" + py.Str(status.At(k))
	}
	out += " ready=" + yesNo(status.At("ready"))
	if py.Truthy(title) {
		out += " title=" + py.Str(title)
	}
	return out
}

// parsePRStatusMessage reads a `pr-status:` message of sv-watch; title is nil when the message has none.
func parsePRStatusMessage(text string) (taskID, url string, status *Obj, title any, err error) {
	m := prStatusMessageRE.FullMatch(py.Strip(text))
	if m == nil {
		return "", "", nil, nil, fail("not a pr-status message: %s", py.Repr(text))
	}
	status = py.NewObject()
	for i, k := range prStatusFields {
		status.Set(k, m.Group(i+3))
	}
	status.Set("ready", m.Group(6) == "yes")
	if problems := prStatusErrors(status, "pr"); len(problems) > 0 {
		return "", "", nil, nil, failLines(problems)
	}
	return m.Group(1), m.Group(2), status, m.V(7), nil
}

// prCIMessage is the `pr-ci:` message for one open PR (references/queues-batches-prs.md 6.19), or nil. `failed` once no
// check run is still running (GitHub re-runs only a finished run), unless task.pr_ci already records that failure; `passed`
// when CI succeeds after a recorded failure. tries counts the earlier heads that failed since CI last passed; rerun=yes
// means that this head already failed before and its checks ran again.
func prCIMessage(task *Obj, url string, pr *Obj) any {
	head := pr.V("headRefOid")
	if strings.ToLower(pr.S("state")) != "open" || !py.Truthy(head) {
		return nil
	}
	checks := objects(py.Items(py.Or(pr.V("statusCheckRollup"), []any{})))
	if slices.ContainsFunc(checks, func(c *Obj) bool { return checkPending(c) && !isStatusContext(c) }) {
		return nil
	}
	recorded := orEmpty(task.V("pr_ci")).V(url)
	at, failed := "", false
	for _, c := range checks {
		if checkFailed(c) {
			failed = true
			at = max(at, py.Str(py.Or(py.Or(c.V("completedAt"), c.V("startedAt")), "-")))
		}
	}
	if !failed {
		if py.Truthy(recorded) && len(checks) > 0 && !slices.ContainsFunc(checks, checkPending) {
			return "pr-ci: " + py.Str(task.At("id")) + " " + url + " passed"
		}
		return nil
	}
	sameHead, tries := false, 0
	if record := orEmpty(recorded); record.Len() > 0 {
		sameHead = py.Equal(record.At("head"), head)
		if sameHead && at <= py.Str(record.At("at")) {
			return nil
		}
		tries, _ = py.ToInt(record.At("tries"))
		if !sameHead {
			tries++
		}
	}
	return "pr-ci: " + py.Str(task.At("id")) + " " + url + " failed head=" + py.Str(head) + " at=" + at + " tries=" + py.Str(tries) + " rerun=" + yesNo(sameHead)
}

// prConflictMessage is the `pr-conflict:` message for one PR that conflicts with its base branch
// (references/queues-batches-prs.md 6.19), or nil when task.pr_conflict already records that head and base.
func prConflictMessage(task *Obj, url string, pr *Obj) any {
	head, base := pr.V("headRefOid"), pr.V("baseRefName")
	if !py.Truthy(head) || !py.Truthy(base) || py.Equal(orEmpty(task.V("pr_conflict")).V(url), py.Obj("head", head, "base", base)) {
		return nil
	}
	return "pr-conflict: " + py.Str(task.At("id")) + " " + url + " head=" + py.Str(head) + " base=" + py.Str(base)
}

// prClosedActions are the open user actions of a note that end when the PR url is merged or closed (follow-ups, close_on:
// pr_closed).
func prClosedActions(sections *Obj, url string) []*Obj {
	return slices.DeleteFunc(objects(parseUserActions(sectionText(sections, uaSection))), func(ua *Obj) bool {
		return !uaOpen(ua) || !py.Truthy(ua.At("id")) || ua.At("detector") != "pr_closed" || ua.At("url") != url
	})
}

type trackedPR struct {
	task, row *Obj
	note      string
}

func prEnded(status *Obj) bool { return py.InStrings(status.V("state"), []string{"merged", "closed"}) }

// prStatusRows are the pr rows of the live tasks to read: a merged or closed row that has its title is read again only
// while an action waits for its end. notes is {uid: text}.
func prStatusRows(state, notes *Obj) []trackedPR {
	var out []trackedPR
	for _, task := range objectsAt(state, "tasks") {
		text := notes.S(task.S("uid"))
		for _, row := range prRows(text) {
			if !prEnded(orEmpty(row.V("status"))) || !py.Truthy(row.V("title")) || len(prClosedActions(sectionsOf(text), row.S("url"))) > 0 {
				out = append(out, trackedPR{task, row, text})
			}
		}
	}
	return out
}

// prStatusPoll are the `pr-status:` messages for the pr rows of the live tasks whose status on GitHub differs from the
// row's or whose PR has ended while an action still waits for that, and `pr-conflict:` or `pr-ci:` messages for their merge
// conflicts and CI failures (of the first task not on hold when several name the PR), from prs (fetchPRs). memo keeps what
// was sent, so a status, a conflict, or a failure is sent once until sv records it. A PR whose CI only started again keeps
// its row, unless that changes ready (ADR 36).
func prStatusPoll(state, notes, prs *Obj, memo *watchMemo, rules *Obj) []string {
	messages, read := []string{}, map[string]bool{}
	for _, tracked := range prStatusRows(state, notes) {
		task, row, url := tracked.task, tracked.row, tracked.row.S("url")
		pr := prs.O(url)
		if pr == nil {
			continue
		}
		status := prStatus(pr, mergeReadyRule(rules, url))
		title := any(strings.Join(py.Split(py.Str(py.Or(pr.V("title"), ""))), " "))
		if title == "" {
			title = row.V("title")
		}
		// Keyed by the row's status too, so a row rewritten without its status (a replaced group) gets it again.
		due := prEnded(status) && len(prClosedActions(sectionsOf(tracked.note), url)) > 0
		pair, key := []any{row.V("status"), row.V("title"), status, title, due}, py.Str(task.At("id"))+" "+url
		sameTitle := py.Equal(title, row.V("title"))
		ciStarted := status.S("ci") == "pending" && sameTitle && py.Equal(status, orEmpty(row.V("status")).Copy("ci", "pending"))
		changed := !sameTitle || !py.Equal(status, row.V("status"))
		if (due || changed && !ciStarted) && !py.Equal(memo.prStatus[key], pair) {
			memo.prStatus[key] = pair
			messages = append(messages, prStatusMessage(task.At("id"), url, status, title))
		}
		if held(task) || read[url] {
			continue
		}
		read[url] = true
		// GitHub runs no pull_request workflow on a conflicting PR, so its CI is handled after the conflict.
		problem := prCIMessage
		if py.InStrings(status.V("state"), []string{"open", "draft"}) && pr.S("mergeable") == "CONFLICTING" {
			problem = prConflictMessage
		}
		message := problem(task, url, pr)
		if message != nil && memo.prProblem[url] != message {
			messages = append(messages, message.(string))
		}
		memo.prProblem[url] = message
	}
	return messages
}

// prStatusOps are the note ops that record one `pr-status:` message on a task note: art_set of the url's rows, a summary of
// every pr row, the merge-ready user action (auto=pr_ready), added when every open PR of the task is ready and acked when
// that no longer holds, and the acks of the follow-ups that the end of the PR completes.
func prStatusOps(taskID, text, url string, status *Obj, now string, title any) ([]any, error) {
	rows, fields, ops := prRows(text), py.Obj("status", status), []any{}
	if py.Truthy(title) {
		fields.Set("title", title)
	}
	for _, r := range rows {
		if r.S("url") == url {
			ops = append(ops, py.Obj("op", "art_set", "n", r.At("n"), "fields", fields))
			r.Set("status", status)
		}
	}
	if len(ops) == 0 {
		return nil, fail("%s is not a pr row of %s's note", url, taskID)
	}
	name := func(r *Obj) string { return strings.TrimPrefix(py.Str(artText(r)), "pr ") }
	var shown, labels []string
	ready := true
	for _, r := range rows {
		if py.Truthy(r.V("status")) {
			shown = append(shown, name(r)+" "+prStatusText(r.O("status")))
		}
		if s := orEmpty(r.V("status")); !prEnded(s) {
			labels = append(labels, name(r))
			ready = ready && py.Truthy(s.V("ready"))
		}
	}
	ops = append(ops, py.Obj("op", "summary", "text", "PR: "+strings.Join(shown, "、")))
	sections := sectionsOf(text)
	asked := slices.DeleteFunc(objects(parseUserActions(sectionText(sections, uaSection))), func(ua *Obj) bool {
		return !uaOpen(ua) || !py.Truthy(ua.V("id")) || ua.S("detector") != "pr_ready"
	})
	if labels != nil && ready {
		if len(asked) == 0 {
			ask := prReadyAsk[noteLang(requestText(sections.V("概要")))]
			ops = append(ops, py.Obj("op", "ua_add", "ua", py.Obj("kind", "auto", "detector", "pr_ready", "since", now,
				"description", strings.ReplaceAll(ask, "{labels}", strings.Join(labels, ", ")))))
		}
	} else {
		ops = append(ops, ackOps(asked)...)
	}
	if prEnded(status) {
		ops = append(ops, ackOps(prClosedActions(sections, url))...)
	}
	return ops, nil
}

func ackOps(actions []*Obj) []any {
	var ops []any
	for _, ua := range actions {
		ops = append(ops, py.Obj("op", "ua_ack", "id", ua.At("id")))
	}
	return ops
}
