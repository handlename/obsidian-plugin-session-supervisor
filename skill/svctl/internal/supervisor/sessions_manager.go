package supervisor

import (
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	hubWaitMinutes    = 30
	reviewWaitMinutes = 120
	// A start this long after the one before it begins a new row: the manager stayed up. Longer than the longest delay and
	// the time until sv acts on it, so that an hourly start never looks like that.
	restartRowMinutes = 120
)

var (
	// Minutes from the last automatic start of a project manager to the next one, by the number of its starts in a row: a
	// failed resume is replaced at once, and a manager that keeps ending is started at most once an hour (references/projects.md 6.12).
	restartDelays = []int{0, 0, 10, 30, 60}
	// Reserved user action prefixes, in English and in Japanese (a note's actions are written in its language, noteLang).
	hubWaitPrefixes    = []string{"Hub wait {wid} (", "マネージャーの回答待ち {wid} ("}
	reviewWaitPrefixes = []string{"Review wait {wid} (", "レビュー待ち {wid} ("}
)

// parseTime is _parse_time: a time without a zone is local.
func parseTime(v any) (py.Time, bool) {
	s, ok := v.(string)
	if !ok {
		return py.Time{}, false
	}
	t, err := py.FromISO(strings.ReplaceAll(s, "Z", "+00:00"))
	if err != nil {
		return py.Time{}, false
	}
	if t.Naive {
		local := time.Date(t.Year(), t.Month(), t.Day(), t.Hour(), t.Minute(), t.Second(), t.Nanosecond(), time.Local)
		// A sum of this time keeps the offset, as in Python.
		_, offset := local.Zone()
		t = py.Time{Time: local.In(time.FixedZone("", offset))}
	}
	return t, true
}

// mustTime is a recorded time that arithmetic follows, where Python raises on None.
func mustTime(v any) py.Time {
	t, ok := parseTime(v)
	if !ok {
		py.Raise("TypeError", "unsupported operand type(s) for -: 'datetime.datetime' and 'NoneType'")
	}
	return t
}

// held reports whether the sessions of a task or project must not be started.
func held(item *Obj) bool {
	return py.Truthy(item.V("cancel")) || py.Truthy(item.V("user_hold")) || py.Truthy(item.V("artifacts_quarantine"))
}

func gone(session *Obj) bool {
	return py.InStrings(session.V("observed_state"), []string{"terminated", "missing"})
}

// waits are the workers whose wait for their project manager crossed a threshold and has no wait user action yet. The user
// can do nothing about a wait for a manager that the supervisor starts again (recorded so, or in restarting: project ids),
// and the wait counts anew from that start, or from resumedAt, when `svctl session` last resumed managers.
func waits(state *Obj, now any, hubMinutes, reviewMinutes int, restarting []any, resumedAt any) ([]any, error) {
	nowT, ok := parseTime(now)
	if !ok {
		return nil, fail("--now %s is not an ISO time", py.ReprV(now))
	}
	tasks := py.NewObject()
	for _, t := range objectsAt(state, "tasks") {
		if py.Truthy(t.V("project_id")) {
			tasks.Set(py.Str(t.At("id")), t)
		}
	}
	down, started := slices.Clone(restarting), map[string]time.Time{}
	for _, p := range objects(projects(state)) {
		m := orEmpty(p.V("manager"))
		if intended := m.S("intended_state"); !held(p) && (intended == "queued" || intended == "running" && gone(m)) {
			down = append(down, p.At("id"))
		}
		restarts := listAt(m, "restarts")
		for _, at := range restarts {
			t, ok := parseTime(at)
			if !ok && len(restarts) > 1 {
				py.Raise("TypeError", "'>' not supported between instances of 'datetime.datetime' and 'NoneType'")
			}
			if id := py.Str(p.At("id")); ok && t.After(started[id]) {
				started[id] = t.Time
			}
		}
	}
	over := func(since, projectID any, minutes int) bool {
		latest, ok := parseTime(since)
		if !ok {
			return false
		}
		if t := started[py.Str(projectID)]; t.After(latest.Time) {
			latest.Time = t
		}
		if t, ok := parseTime(resumedAt); ok && t.After(latest.Time) {
			latest = t
		}
		return nowT.Sub(latest.Time) > time.Duration(minutes)*time.Minute
	}
	found := []any{}
	for _, w := range objectsAt(state, "workers") {
		task := find(tasks, w.V("task_id"))
		if task == nil || py.Truthy(task.V("cancel")) || py.Truthy(w.V("replaced_by")) || py.In(task.At("project_id"), down...) {
			continue
		}
		asked := func(prefixes []string) bool {
			for _, ua := range objectsAt(task, "user_actions") {
				for _, prefix := range prefixes {
					if strings.HasPrefix(ua.S("description"), strings.ReplaceAll(prefix, "{wid}", py.Str(w.At("id")))) {
						return true
					}
				}
			}
			return false
		}
		projectID := task.At("project_id")
		base := py.Obj("worker_id", w.At("id"), "task_id", task.At("id"), "project_id", projectID)
		if orEmpty(w.V("last_report")).S("status") == "awaiting_manager" &&
			py.InStrings(w.V("observed_state"), []string{"idle", "needs_input"}) && !asked(hubWaitPrefixes) &&
			over(w.V("awaiting_since"), projectID, hubMinutes) {
			found = append(found, base.Copy("kind", "hub", "since", w.V("awaiting_since")))
		}
		review := orEmpty(w.V("review"))
		if review.S("state") == "requested" && !asked(reviewWaitPrefixes) && over(review.V("at"), projectID, reviewMinutes) {
			found = append(found, base.Copy("kind", "review", "review_id", review.At("id"), "since", review.V("at")))
		}
	}
	return found, nil
}

func resumableManager(manager *Obj) bool {
	return manager.S("runtime") == "herdr" && uuidRE.Match(manager.S("session_id")) != nil
}

// restartRow are the recorded starts since the manager last stayed up, oldest first.
func restartRow(manager *Obj, now py.Time) []any {
	row, after := listAt(manager, "restarts"), now
	for i := len(row) - 1; i >= 0; i-- {
		t := mustTime(row[i])
		if after.Sub(t.Time) > restartRowMinutes*time.Minute {
			return slices.Clone(row[i+1:])
		}
		after = t
	}
	return slices.Clone(row)
}

// restartDue is when the supervisor may start this gone manager again; false when it may now.
func restartDue(manager *Obj, now py.Time) (time.Time, bool) {
	row := restartRow(manager, now)
	if len(row) == 0 {
		return time.Time{}, false
	}
	due := mustTime(row[len(row)-1]).Add(time.Duration(restartDelays[min(len(row), len(restartDelays)-1)]) * time.Minute)
	return due, due.After(now.Time)
}

// vanishedManagers are the handles of the running herdr managers whose terminal is gone from `hc ls --all` (ownTerminals)
// and that can be resumed: after a machine or Herdr restart `svctl session` resumes them (launch-plan --resume --run). A manager with
// `resumed_at` already had its resume and is left to the supervisor (references/projects.md 6.12); one of a project on hold
// stays stopped.
func vanishedManagers(state *Obj, terminals []any) []string {
	found := []string{}
	names := terminalObjects(terminals)
	for _, p := range objects(projects(state)) {
		m := orEmpty(p.V("manager"))
		if m.S("intended_state") == "running" && resumableManager(m) && !py.Truthy(m.V("resumed_at")) && !held(p) &&
			firstWith(names, "name", managerHandle(p)) == nil {
			found = append(found, managerHandle(p))
		}
	}
	return found
}

// managerReconcile are the decisions for one manager session from rows (managerRowsFromHC) and an optional summary of its
// latest message.
// rows: objects with session_id, started_by, and running / archived flags.
// events: {"last_message_ref": string or nil, "pending_approval": bool}; when nil, handle_turn and pending_approval are not
// judged, and a gone manager counts as one without a conversation to resume.
// now: ISO time; when nil, the recorded restarts are not judged. onHold: its project is on hold.
func managerReconcile(manager *Obj, rows []any, events *Obj, now any, onHold bool) []any {
	sid, intended := manager.V("session_id"), manager.S("intended_state")
	previous := listAt(manager, "previous_session_ids")
	decisions := []any{}
	decide := func(kind string, more ...any) {
		decisions = append(decisions, py.Obj("decision", kind).Copy(more...))
	}
	var row *Obj
	for _, r := range objects(rows) {
		rid, archived, by := r.V("session_id"), py.Truthy(r.V("archived")), r.V("started_by")
		// Listed until archived, so its user action is resolved by observing the archive.
		if !archived && (py.In(by, previous...) || sid != nil && py.Equal(by, sid)) {
			decide("foreign_session", "session_id", rid)
		}
		if !archived && py.In(rid, previous...) {
			decide("stale_previous", "session_id", rid)
		}
		if sid != nil && py.Equal(rid, sid) {
			row = r
		}
	}
	if sid == nil || intended == "queued" {
		return decisions
	}
	last := events.V("last_message_ref")
	if row == nil || py.Truthy(row.V("archived")) {
		nowT, judged := parseTime(now)
		var due time.Time
		waiting := false
		if judged {
			due, waiting = restartDue(manager, nowT)
		}
		switch {
		case intended == "terminated":
			if row != nil {
				decide("update", "observed_state", "terminated")
			} else if !gone(manager) {
				decide("update", "observed_state", "missing")
			}
		case onHold:
			decide("update", "observed_state", "missing")
		case waiting:
			decide("restart_wait", "until", py.ISO(due))
			decide("update", "observed_state", "missing")
		default:
			// The same conversation once, when there is one; a session that does not stay up is replaced.
			kind, terminal := "replace", "finished"
			if resumableManager(manager) && py.Truthy(last) && !py.Truthy(manager.V("resumed_at")) &&
				!(judged && len(restartRow(manager, nowT)) > 0) {
				kind = "resume"
			}
			if row == nil {
				terminal = "gone"
			}
			decide(kind, "session_id", sid, "terminal", terminal)
		}
		return decisions
	}
	if py.Truthy(manager.V("resumed_at")) {
		decide("resumed", "session_id", sid)
	}
	running, observed := py.Truthy(row.V("running")), "idle"
	if running {
		observed = "running"
	} else if py.Truthy(events.V("pending_approval")) {
		observed = "needs_input"
		decide("pending_approval", "session_id", sid)
	}
	decide("update", "observed_state", observed)
	if !running && py.Truthy(last) && !py.Equal(last, orEmpty(manager.V("last_report")).V("message_ref")) {
		decide("handle_turn", "message_ref", last)
	}
	return decisions
}
