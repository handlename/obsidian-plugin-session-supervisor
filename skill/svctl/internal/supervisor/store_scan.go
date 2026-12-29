package supervisor

import (
	"maps"
	"math"
	"os"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// projectEditSettle is how long a project note must stay unchanged before its edit is reported, so the manager never
// reads a half-written note. It also holds back a running task's request (row 27).
const projectEditSettle = 60 * time.Second

func uaSummary(ua *Obj) *Obj {
	out := py.NewObject()
	for _, k := range []string{"id", "kind", "assignee", "detector", "answer_required", "done", "description", "body", "answer",
		"done_marked", "thread", "rule", "url"} {
		out.Set(k, ua.At(k))
	}
	return out
}

// uaBrief is an open action whole, a done one as its id, kind, and description: a long-running note has many done ones,
// and what is printed stays in the reader's context.
func uaBrief(ua *Obj) *Obj {
	if uaOpen(ua) {
		return uaSummary(ua)
	}
	return py.Obj("id", ua.At("id"), "kind", ua.At("kind"), "description", ua.At("description"), "done", true)
}

func uaBriefs(uas []*Obj) []any {
	out := []any{}
	for _, ua := range uas {
		out = append(out, uaBrief(ua))
	}
	return out
}

func scanCtx(kind string, item, viewItem *Obj, workers []any, live, duplicate bool, rows []any) (*Obj, []string) {
	uas := objects(py.Items(py.Or(viewItem.V("user_actions"), []any{})))
	// done/user confirms a task whose only open item is the completion ask, or, with nothing open, whose workers are done
	// (the user checked the last @user subtask): anything else open is cancelled (row 15).
	settled := kind == "task"
	if settled {
		for _, st := range objects(itemsAt(viewItem, "subtasks")) {
			settled = settled && py.Truthy(st.At("done"))
		}
	}
	if settled && len(uas) == 0 {
		rest := viewItem.Copy("user_actions", []any{}, "subtasks", []any{})
		settled = deriveStatus(rest, indexByID(objects(workers))) == "done"
	}
	confirmable := settled
	for _, ua := range uas {
		confirmable = confirmable && ua.V("detector") == "task_done"
	}
	active := false
	if kind == "project" {
		active = occupies(dictOrEmpty(item.V("manager")))
	} else {
		for _, w := range objects(workers) {
			active = active || py.Equal(w.V("task_id"), item.V("id")) && occupies(w)
		}
	}
	var needs []string
	if live && kind == "task" && viewItem.Len() > 0 {
		needs = artifactNeeds(viewItem, workers, rows)
	}
	return py.Obj("tracked", true, "live", live, "kind", kind, "active", active, "duplicate", duplicate,
		"hold", dictOrEmpty(item.V("user_hold")).V("reason"), "open_ua", len(uas) > 0, "confirmable", confirmable,
		"done_proposed", py.Truthy(item.V("done_proposed")), "artifacts_ok", len(needs) == 0), needs
}

func proposedUID(path string, taken map[string]bool) (string, error) {
	info, err := os.Stat(path)
	if err != nil {
		return "", err
	}
	// Python has the time as a float and rounds it to microseconds, which can reach the next second.
	born := birthTime(info)
	seconds, rest := math.Modf(float64(born.Unix()) + float64(1e-9*float64(born.Nanosecond())))
	if math.RoundToEven(rest*1e6) >= 1e6 {
		seconds++
	}
	return freeUID(py.Time{Time: time.Unix(int64(seconds), 0), Naive: true}, taken), nil
}

func recentlyChanged(path string) bool {
	info, err := os.Stat(path)
	return err == nil && Now().Sub(info.ModTime()) < projectEditSettle
}

// warningSHA identifies the invalid status and assignee that a warning was given for.
func warningSHA(cur *Obj) string {
	pair := pairOf(cur)
	return textSHA(jsonLine(pair[:]))
}

// notesScan is the events for the notes the user changed (3.4 (2)), without writing anything.
func notesScan(state, texts, uids *Obj, vault any) (*Obj, error) {
	view := joinView(state, notesByUID(texts, uids))
	pending := pendingEntries(state, texts, uids)
	folder, _ := vault.(string)
	recent := func(rel string) bool { return folder != "" && recentlyChanged(py.Join(folder, rel)) }
	type tracked struct {
		uid, key, kind string
		item           *Obj
		live           bool
	}
	var notes []tracked
	isTracked := map[string]bool{}
	kinds := []tracked{{key: "tasks", kind: "task", live: true}, {key: "projects", kind: "project", live: true}, {key: "history", kind: "task"}}
	for _, t := range kinds {
		for _, item := range objects(itemsAt(state, t.key)) {
			if uid := item.S("uid"); uid != "" && !isTracked[uid] {
				isTracked[uid] = true
				notes = append(notes, tracked{uid, t.key, t.kind, item, t.live})
			}
		}
	}
	events, warnings := []any{}, []string{}
	warned := dictOrEmpty(dictOrEmpty(state.V("supervisor")).V("note_warnings"))
	for _, n := range notes {
		uid, item := n.uid, n.item
		rels := uids.L(uid)
		if len(rels) == 0 {
			if n.live && !(pending.Has(uid) && createsNote(pending.O(uid))) {
				warnings = append(warnings, py.Str(item.V("id"))+": note "+uid+" ("+py.Str(item.V("note"))+") not found")
			}
			continue
		}
		rel := rels[0].(string)
		text := texts.At(rel).(string)
		cur := noteValues(text)
		before := item.V("note_seen")
		if pending.Has(uid) {
			before = pending.O(uid).V("before")
		}
		seen := cur
		if py.Truthy(before) {
			seen = py.Dict(before)
		}
		props, bodyText, _ := parseFrontmatter(text)
		body := parseSections(bodyText)
		rows, _ := parseArtifacts(body.S(artSection))
		ctx, needs := scanCtx(n.kind, item, withID(objects(itemsAt(view, n.key)), item.At("id")), py.Items(view.At("workers")), n.live, len(rels) > 1, rows)
		result := userTransition(seen, cur, ctx).(*Obj)
		uas := objects(parseUserActions(body.S(uaSection)))
		if result.V("event") == "none" {
			marked, asked := false, false
			for _, ua := range uas {
				open, id := uaOpen(ua), ua.At("id")
				marked = marked || open && py.Truthy(ua.At("done_marked")) && py.Truthy(id)
				asked = asked || open && id == nil && ua.At("kind") == "req"
			}
			pair := pairOf(cur)
			if marked {
				// The user checked 完了にする: the item is acked now, whoever the assignee is (row 25).
				result = result.Copy("event", "ua_done", "row", 25)
			} else if asked && n.kind == "task" && n.live && !py.Truthy(ctx.V("hold")) &&
				(pair == noteAgentResume[0] || pair == [2]any{externalPair[0], externalPair[1]}) {
				// A request written while the task runs is read without a pause once the user has left it for a while (row 27).
				if recent(rel) {
					continue
				}
				result = result.Copy("event", "request", "row", 27)
			}
		}
		event := result.V("event")
		// A change that needs nothing (an answer or checkbox edit, a paused note moved between user values) is not
		// printed; it is acked with the next event of the note. AC-12: nothing happens while the assignee is user.
		if event == "none" && !py.Truthy(result.V("clear_invalid")) || event == "project_edit" && recent(rel) {
			continue
		}
		hold := dictOrEmpty(item.V("user_hold"))
		if event == "invalid" && hold.V("reason") == "invalid" && samePair(pairOf(hold), pairOf(cur)) {
			continue
		}
		warning := ""
		if event == "invalid" && !n.live {
			// A stub has no user_hold (plan #19): its warning is recorded in note_warnings like an untracked note's.
			if warning = warningSHA(cur); warned.V(uid) == warning {
				continue
			}
		}
		out := result.Copy("uid", uid, "path", rel, "id", item.V("id"), "kind", n.kind, "live", n.live, "seen", objOrNil(seen),
			"cur", objOrNil(cur), "actions", uaBriefs(uas))
		if n.kind == "task" {
			out.Set("subtasks", parseSubtasks(body.S(stSection)))
		}
		if event == "wait" {
			out.Set("waiting_for", props.V("waiting_for"))
		}
		if event == "project_edit" {
			out.Set("sections", py.List(docChanges(seen, cur)))
		}
		if len(needs) > 0 {
			out.Set("needs", py.List(needs))
		}
		if warning != "" {
			out.Update(py.Obj("warning_key", uid, "warning_sha", warning))
		}
		events = append(events, out)
	}
	taken := maps.Clone(isTracked)
	for _, uid := range uids.Keys() {
		taken[uid] = true
	}
	for _, rel := range texts.Keys() {
		text := texts.V(rel).(string)
		props, bodyText, _ := parseFrontmatter(text)
		uid := props.S("uid")
		kind := noteKind(props)
		if kind == nil || isTracked[uid] {
			continue
		}
		cur := noteValues(text)
		if uid != "" && formerNote(props, bodyText) {
			if event := formerFollowUp(uid, rel, kind, props, bodyText, cur); event != nil {
				events = append(events, event)
			}
			continue
		}
		result := userTransition(nil, cur, py.Obj("tracked", false)).(*Obj)
		if result.V("event") == "none" {
			continue
		}
		out := result.Copy("uid", py.Or(uid, nil), "path", rel, "kind", kind, "cur", objOrNil(cur))
		if result.V("event") == "invalid" {
			key, sha := uid, warningSHA(cur)
			if key == "" {
				key = rel
			}
			if warned.V(key) == sha {
				continue
			}
			out.Update(py.Obj("warning_key", key, "warning_sha", sha))
		}
		sections := parseSections(bodyText)
		out.Update(py.Obj("title", props.V("title"), "request", py.Strip(sections.S(overviewSection)),
			"lang", noteLang(sections.S(overviewSection)), "parent", props.V("parent"),
			"project_id", parentProjectID(state, props.V("parent")), "proposed_by", props.V("proposed_by"), "follows", props.V("follows"),
			"actions", uaBriefs(objects(parseUserActions(sections.S(uaSection))))))
		if kind == "task" {
			out.Set("subtasks", parseSubtasks(sections.S(stSection)))
		}
		if uid == "" && folder != "" {
			proposed, err := proposedUID(py.Join(folder, rel), taken)
			if err != nil {
				return nil, err
			}
			out.Set("proposed_uid", proposed)
			taken[proposed] = true
		}
		events = append(events, out)
	}
	return py.Obj("events", events, "warnings", py.List(warnings)), nil
}

var formerMarkRE = py.Compile(`\^(?:sv-log-[\w-]+|sv-art-\d+)[ \t]*$|<!--[ \t]*sv(?:-art)? `, "m")

// formerNote reports a note that commit wrote for a task that no longer is in state (its stub left the history window).
func formerNote(props *Obj, body string) bool {
	return py.Truthy(props.V("completed_at")) || formerMarkRE.Test(body)
}

// formerFollowUp is nil for done/archived or anything but backlog/agent. backlog/agent is a reopen (#16) without a stub,
// carrying the actions (unnumbered `### @agent` requests have no id) and the highest artifact number, so the new T-id
// keeps the uid and starts its own rows.
func formerFollowUp(uid, rel string, kind any, props *Obj, body string, cur *Obj) *Obj {
	if pairOf(cur) != noteAgentResume[1] {
		return nil
	}
	sections := parseSections(body)
	rows, _ := parseArtifacts(sections.S(artSection))
	last := 0
	for _, row := range objects(rows) {
		last = max(last, toInt(row.At("n")))
	}
	return py.Obj("event", "reopen", "row", 16, "ack", cur, "clear_invalid", false, "uid", uid, "path", rel, "kind", kind,
		"live", false, "former", true, "cur", cur, "title", props.V("title"),
		"request", requestText(sections.V(overviewSection)), "last_artifact_number", last,
		"actions", uaBriefs(objects(parseUserActions(sections.S(uaSection)))), "subtasks", parseSubtasks(sections.S(stSection)))
}

func cmdNotesScan(a args.Values) (int, error) {
	state, err := readJSON(a.S("state"))
	if err != nil {
		return 0, err
	}
	if err := requireV3(state, a.S("state")); err != nil {
		return 0, err
	}
	vault, texts, uids, err := vaultIndex(a.S("state"))
	if err != nil {
		return 0, err
	}
	scan, err := notesScan(state.(*Obj), texts, uids, vault)
	if err != nil {
		return 0, err
	}
	printJSON(scan)
	return 0, nil
}
