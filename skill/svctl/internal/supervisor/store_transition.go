package supervisor

import (
	"slices"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	noteUserValues  = [][2]any{{"in progress", "user"}, {"pending", "user"}, {"backlog", "user"}}
	noteAgentResume = [][2]any{{"in progress", "agent"}, {"backlog", "agent"}}
)

// userTransition classifies a user's change of a note (3.4 (2)). seen and cur are {status, assignee, ua_sha, art_sha};
// seen is nil for an untracked note, cur nil when the frontmatter cannot be read. ctx: tracked, live, active, hold (nil,
// "pause", "invalid"), open_ua, confirmable (every open user action is a held read action or completion ask),
// done_proposed, kind ("task" or "project"), duplicate, artifacts_ok.
// It returns {event, row, ack, clear_invalid[, pause]}: row is the table row (0 for no change), ack the values to copy
// into note_seen once handled (an invalid change acks nothing; a status change leaves an artifact change for later).
func userTransition(seen, cur, ctx *Obj) any {
	is := func(key string) bool { return py.Truthy(ctx.V(key)) }
	hold := ctx.V("hold")
	result := func(event string, row any, ack *Obj) *Obj {
		return py.Obj("event", event, "row", row, "ack", objOrNil(ack), "clear_invalid", hold == "invalid" && event != "invalid")
	}
	if !is("tracked") {
		switch {
		case cur == nil || cur.V("assignee") != "agent":
			return result("none", 2, nil)
		case cur.V("status") == "backlog":
			return result("pickup", 1, cur)
		}
		return result("invalid", 3, nil)
	}
	pair := pairOf(cur)
	task := ctx.V("kind") == "task"
	if cur == nil || is("duplicate") || !py.InStrings(pair[0], noteStatuses) || !py.InStrings(pair[1], noteAssignees) ||
		pair == [2]any{"pending", "agent"} || pair == [2]any{"waiting", "agent"} || !task && pair[0] == "waiting" ||
		pair[1] == "external" && (!task || !py.InStrings(pair[0], []string{"waiting", "done", "archived"}) && seen.V("assignee") != "external") {
		return result("invalid", 4, seen)
	}
	prev := pairOf(seen)
	if !samePair(pair, prev) && pair[1] == "external" && pair[0] != "waiting" {
		// A drag on the user's kanban changes only the status: outside its waiting column a card is the user's.
		pair[1] = "user"
	}
	artChanged := !py.Equal(cur.V("art_sha"), seen.V("art_sha"))
	// A project-note edit left out of another event's ack is reported by the next scan.
	docChanged := ctx.V("kind") == "project" && len(docChanges(seen, cur)) > 0
	docKept := cur
	if docChanged {
		docKept = cur.Copy("doc_shas", seen.V("doc_shas"))
	}
	if samePair(pair, prev) {
		switch {
		case artChanged && (!ctx.Has("artifacts_ok") || is("artifacts_ok") || !(is("live") && task)):
			return result("artifacts_edit", 22, docKept)
		case artChanged:
			return result("artifacts_broken", 23, docKept)
		case docChanged:
			return result("project_edit", 26, cur)
		case pair == noteUserValues[0] && is("open_ua"):
			// A checkbox or sub-item edit alone never needs handling: answers are read on resume.
			return result("none", 10, cur)
		}
		return result("none", 0, cur)
	}
	ack := docKept
	if artChanged {
		ack = docKept.Copy("art_sha", seen.V("art_sha"))
	}
	if prev[0] == "archived" {
		return result("invalid", 19, seen)
	}
	if pair[0] == "archived" {
		if task {
			return result("cancel", 17, ack)
		}
		return result("close", 18, ack)
	}
	resume, userValue := slices.Contains(noteAgentResume, pair), slices.Contains(noteUserValues, pair)
	if task && !is("live") && resume {
		// A stub has no worker or hold to resume: handing it to the agent is a reopen whatever it showed before.
		return result("reopen", 16, ack)
	}
	done := pair == [2]any{"done", "user"}
	pauseRow := func(row int) *Obj {
		if !is("active") {
			row = 7
		}
		return result("pause", row, ack)
	}
	switch {
	case pair[0] == "waiting":
		// waiting/user is a status set by hand without the assignee.
		if is("live") && (hold == "pause" || prev[0] == "in progress" || prev[0] == "waiting") {
			return result("wait", 28, ack)
		}
	case hold == "pause":
		switch {
		case resume:
			return result("resume", 8, ack)
		case userValue:
			return result("none", 9, ack)
		case task && pair[0] == "done":
			return result("cancel", 15, ack)
		case !task && done && (prev[0] == "done" || prev[0] == "in progress" || prev[0] == "pending"):
			return result("confirm", 14, ack)
		}
	case prev[0] == "in progress" || prev[0] == "waiting":
		by := prev[1]
		switch {
		case (by == "agent" || by == "external") && userValue:
			return pauseRow(5)
		case by == "user" && slices.Contains(noteUserValues[1:], pair):
			return pauseRow(6)
		case by == "agent" && pair == noteAgentResume[1]:
			return result("restore", 12, ack)
		case by == "user" && pair == noteAgentResume[0] && !task && is("done_proposed"):
			return result("reject_done", 24, ack)
		case (by == "user" || by == "external") && resume:
			return result("resume", 11, ack)
		case task && done && is("confirmable"):
			return result("confirm", 13, ack)
		case task && pair[0] == "done":
			return result("cancel", 15, ack)
		case !task && done:
			return result("confirm", 14, ack)
		}
	case prev == [2]any{"done", "agent"}:
		switch {
		case done && task:
			return result("confirm", 13, ack)
		case done:
			return result("confirm", 14, ack)
		case pair == noteAgentResume[1]:
			return result("reopen", 16, ack)
		case !task && pair[0] == "in progress":
			return result("reject_done", 21, ack).Copy("pause", pair[1] == "user")
		}
	case prev == [2]any{"done", "user"}:
		switch pair {
		case [2]any{"done", "agent"}:
			return result("restore", 20, ack)
		case noteAgentResume[1]:
			return result("reopen", 16, ack)
		}
	}
	return result("invalid", nil, seen)
}
