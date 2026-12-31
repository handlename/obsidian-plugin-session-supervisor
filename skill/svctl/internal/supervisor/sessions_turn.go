package supervisor

import (
	"os"
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// managersResumed is touched by `svctl session` when it resumed a manager, which it cannot record in state.json.
const managersResumed = ".supervisor/managers-resumed"

// The question that earlier versions asked instead of a fourth replacement: acked when found, never asked again.
var oldReplacementQuestionRE = py.Compile(`disappeared 3 times|3 ?(?:回|度)(?:も|続けて|連続で)?(?:消|失|いなく|見つから|停止|止ま|終了)`)

// runner starts a program and captures its output, as run1 does.
type runner = func(argv ...string) (Result, error)

func hcJSONWith(run runner, argv ...string) (any, error) {
	done, err := run(argv...)
	if err != nil {
		return nil, err
	}
	if done.Code != 0 {
		return nil, exitError(argv, done)
	}
	return py.Decode(done.Stdout)
}

func exitError(argv []string, done Result) error {
	return fail("%s exited with %d: %s", strings.Join(argv, " "), done.Code, errorOutput(done))
}

func errorOutput(done Result) string {
	if done.Stderr != "" {
		return py.Strip(done.Stderr)
	}
	return py.Strip(done.Stdout)
}

// hcJSON is _hc_json with Run.
func hcJSON(argv ...string) (any, error) { return hcJSONWith(run1, argv...) }

// terminalsOf is own_terminals(data.get("terminals", []), prefix). A nil list stands for None, which nothing can go over.
func terminalsOf(data any, prefix string) []any {
	listing := py.Dict(data)
	if !listing.Has("terminals") {
		return []any{}
	}
	if listing.V("terminals") == nil && prefix == "" {
		return nil
	}
	if out := ownTerminals(py.Items(listing.V("terminals")), prefix); out != nil {
		return out
	}
	return []any{}
}

// terminalObjects are the terminals to go over.
func terminalObjects(terminals []any) []*Obj {
	if terminals == nil {
		py.Raise("TypeError", "'NoneType' object is not iterable")
	}
	return objects(terminals)
}

// statusWord is the state word of a terminal: `hc ls` gives status as a word; `hc get` gives {app, state, msg}.
func statusWord(terminal *Obj) any {
	if status, ok := terminal.V("status").(*Obj); ok {
		return status.V("state")
	}
	return terminal.V("status")
}

type herdrSession struct {
	handle  any
	session *Obj
}

// herdrSessions are every herdr worker and manager in the state.
func herdrSessions(state *Obj) []herdrSession {
	var out []herdrSession
	for _, w := range objectsAt(state, "workers") {
		if w.S("runtime") == "herdr" {
			out = append(out, herdrSession{w.V("handle"), w})
		}
	}
	for _, p := range objects(projects(state)) {
		if m := orEmpty(p.V("manager")); m.S("runtime") == "herdr" {
			out = append(out, herdrSession{managerHandle(p), m})
		}
	}
	return out
}

// observeHC are the observed facts of each herdr worker and manager from `hc ls --all --json` terminals (ownTerminals),
// matched by name. `terminal` is the hc name to use in hc commands.
func observeHC(state *Obj, terminals []any, prefix string) []any {
	byName := py.NewObject()
	for _, t := range terminalObjects(terminals) {
		if name := t.S("name"); name != "" {
			byName.Set(name, t)
		}
	}
	out := []any{}
	for _, s := range herdrSessions(state) {
		t := find(byName, s.handle)
		word, observed, blocked := statusWord(t), "idle", any(nil)
		switch {
		case t == nil:
			observed = "missing"
		case t.S("state") == "finished":
			observed = "missing"
			if s.session.S("intended_state") == "terminated" {
				observed = "terminated"
			}
		case word == "working":
			observed = "running"
		case word == "blocked":
			observed = "needs_input"
		}
		if word == "blocked" {
			blocked = t.O("status").V("msg")
		}
		handle, ok := s.handle.(string)
		if !ok {
			py.Raise("TypeError", `can only concatenate str (not "%s") to str`, py.TypeName(s.handle))
		}
		out = append(out, py.Obj("id", handle, "terminal", prefix+handle, "address", t.V("address"), "observed_state", observed,
			"status_state", word, "turn", t.V("turn"), "blocked_msg", blocked, "exit_code", t.V("exit_code"), "reason", t.V("reason"),
			"parent", t.V("parent")))
	}
	return out
}

// managerRowsFromHC are the rows of managerReconcile from `hc ls --all --json` terminals: the manager's own row (by terminal
// name) and a row for each live terminal it started, so its agents show up as foreign sessions. workers: handles of the
// supervisor's workers, which launch-plan starts under their manager and are not foreign.
func managerRowsFromHC(manager *Obj, handle string, terminals, workers []any) []any {
	sid, rows, listed := manager.V("session_id"), []any{}, terminalObjects(terminals)
	own := firstWith(listed, "name", handle)
	if own == nil || sid == nil {
		return rows
	}
	word := statusWord(own)
	rows = append(rows, py.Obj("session_id", sid, "running", word == "working", "archived", own.S("state") == "finished", "blocked", word == "blocked"))
	for _, t := range listed {
		if py.Equal(t.V("parent"), own.V("address")) && t.S("state") == "live" && !py.In(t.V("name"), workers...) {
			rows = append(rows, py.Obj("session_id", py.Or(t.V("name"), t.V("address")), "started_by", sid, "running", true))
		}
	}
	return rows
}

// sessionRow is the observeHC row of a worker with what is recorded, or nil when no rule of references/reconciliation.md
// 6.4 needs it: nothing changed, no new message, no approval waits, and the session is not one that should have ended.
func sessionRow(session, row *Obj, readRef func(string) any) *Obj {
	observed, intended := row.S("observed_state"), session.S("intended_state")
	listed := observed == "running" || observed == "idle" || observed == "needs_input"
	if !listed && (intended == "queued" || gone(session) && (intended == "terminated" || session.S("observed_state") == "terminated")) {
		return nil
	}
	var message any
	if observed != "running" {
		message = readRef(row.S("id"))
	}
	if py.Equal(message, orEmpty(session.V("last_report")).V("message_ref")) {
		message = nil
	}
	ended := intended == "terminated" || py.Truthy(session.V("replaced_by"))
	if !(py.Truthy(message) || !py.Equal(observed, session.V("observed_state")) || observed == "needs_input" || observed == "missing" || listed && ended) {
		return nil
	}
	out := py.NewObject()
	full := row.Copy("recorded", session.V("observed_state"), "new_message", message)
	for _, k := range full.Keys() {
		if full.V(k) != nil {
			out.Set(k, full.V(k))
		}
	}
	return out
}

func herdrHandles(view *Obj) []any {
	handles := []any{}
	for _, w := range objectsAt(view, "workers") {
		if w.S("runtime") == "herdr" {
			handles = append(handles, w.V("handle"))
		}
	}
	return handles
}

func anyBlocked(rows []any) bool {
	return slices.ContainsFunc(objects(rows), func(r *Obj) bool { return py.Truthy(r.V("blocked")) })
}

func managerDecisions(view *Obj, terminals []any, rows *Obj, readRef func(string) any, now string) *Obj {
	workers, out := herdrHandles(view), py.NewObject()
	for _, project := range objects(projects(view)) {
		manager, handle := orEmpty(project.V("manager")), managerHandle(project)
		if manager.S("runtime") != "herdr" {
			continue
		}
		own := managerRowsFromHC(manager, handle, terminals, workers)
		var ref any
		if py.Dict(rows.At(handle)).S("observed_state") != "running" {
			ref = readRef(handle)
		}
		found := managerReconcile(manager, own, py.Obj("last_message_ref", ref, "pending_approval", anyBlocked(own)), now, held(project))
		if !held(project) {
			for _, ua := range objectsAt(project, "user_actions") {
				if oldReplacementQuestionRE.Test(ua.S("description")) {
					found = append(found, py.Obj("decision", "old_question", "id", ua.At("id")))
				}
			}
		}
		// An update to what is recorded says nothing, except for a manager that should have ended.
		ended := manager.S("intended_state") == "terminated" && !gone(manager)
		recorded := py.Obj("decision", "update", "observed_state", manager.V("observed_state"))
		if ended || slices.ContainsFunc(found, func(d any) bool { return !py.Equal(d, recorded) }) {
			out.Set(py.Str(project.At("id")), found)
		}
	}
	return out
}

func managersResumedAt(statePath string) any {
	info, err := os.Stat(py.Join(supervisorDir(statePath), managersResumed))
	if err != nil {
		return nil
	}
	return py.ISO(info.ModTime().Round(time.Microsecond).Local())
}

// turnStart is what a supervisor turn has to handle (references/reconciliation.md 6.4), with only the keys that hold
// something. scan: notesScan. chat: [pending entries, warnings]. terminals: ownTerminals, or nil when hc could not be read.
// readRef(id): the message_ref of a session's latest message, or nil.
func turnStart(view, scan *Obj, chat, terminals []any, readRef func(handle string) any, now, prefix string, resumedAt any) *Obj {
	out := py.NewObject()
	set := func(key string, v any) {
		if py.Truthy(v) {
			out.Set(key, v)
		}
	}
	if py.Truthy(scan.At("events")) || py.Truthy(scan.At("warnings")) {
		set("notes", scan)
	}
	if py.Truthy(chat[0]) || py.Truthy(chat[1]) {
		set("chat", py.Obj("entries", chat[0], "warnings", chat[1]))
	}
	restarting := []any{}
	if terminals != nil {
		rows, found := py.NewObject(), []any{}
		for _, r := range objects(observeHC(view, terminals, prefix)) {
			rows.Set(r.S("id"), r)
		}
		for _, w := range objectsAt(view, "workers") {
			if w.S("runtime") == "herdr" {
				if r := sessionRow(w, rows.O(w.S("handle")), readRef); r != nil {
					found = append(found, r)
				}
			}
		}
		set("sessions", found)
		managers := managerDecisions(view, terminals, rows, readRef, now)
		set("managers", managers)
		watching := func(t *Obj) bool { return t.S("name") == "sv-watch" && t.S("state") == "live" }
		if !slices.ContainsFunc(objects(terminals), watching) {
			set("warnings", []any{prefix + "sv-watch is not running"})
		}
		for _, id := range managers.Keys() {
			restarts := func(d *Obj) bool { return py.In(d.V("decision"), "resume", "replace", "restart_wait") }
			if slices.ContainsFunc(objects(managers.L(id)), restarts) {
				restarting = append(restarting, id)
			}
		}
	}
	waiting, err := waits(view, now, hubWaitMinutes, reviewWaitMinutes, restarting, resumedAt)
	raiseState(err)
	set("waits", waiting)
	set("queued", queuedStarts(view))
	return out
}

// attention is {key: what sv-watch names} of the conditions in a turnStart result that nothing else tells sv about when
// its signal was lost. A key changes with what there is to handle.
// A running session needs nothing, an approval that is already recorded waits for the user, and a manager recorded as
// missing waits for its next start.
func attention(found, view *Obj, maxWorkers int) *Obj {
	out := py.NewObject()
	for _, r := range objectsAt(found, "sessions") {
		id, state, message := py.Str(r.At("id")), r.S("observed_state"), r.V("new_message")
		waits := state == "needs_input" && r.S("recorded") == state
		if state == "running" || !py.Truthy(message) && waits {
			continue
		}
		label := id + " " + state
		if py.Truthy(message) {
			label = id + " has an unread message"
		}
		out.Set(id+" "+state+" "+py.Str(message), label)
	}
	managers := py.NewObject()
	for _, p := range objects(projects(view)) {
		managers.Set(py.Str(p.At("id")), orEmpty(p.V("manager")))
	}
	if decided := orEmpty(found.V("managers")); decided.Len() > 0 {
		for _, id := range decided.Keys() {
			attentionOfManager(out, id, decided.V(id), managers)
		}
	}
	for _, e := range objectsAt(orEmpty(found.V("chat")), "entries") {
		out.Set("chat "+py.Str(e.At("id")), "chat "+py.Str(e.At("id")))
	}
	for _, w := range objectsAt(found, "waits") {
		worker := py.Str(w.At("worker_id"))
		out.Set("wait "+worker+" "+py.Str(w.At("kind"))+" "+py.Str(w.At("since")), worker+" waits for its manager")
	}
	full := len(runningWorkers(view)) >= maxWorkers
	for _, q := range objectsAt(found, "queued") {
		serial := q.O("serial")
		if !q.Has("project") && (full || py.Truthy(q.V("cwd_busy")) || serial.Has("ready") && !py.Truthy(serial.V("ready"))) {
			continue
		}
		ident := q.V("project")
		if !py.Truthy(ident) {
			ident = q.At("id")
		}
		out.Set("start "+py.Str(ident), py.Str(ident)+" can start")
	}
	return out
}

func attentionOfManager(out *Obj, id string, decisions any, managers *Obj) {
	kinds, stays := map[string]bool{}, true
	for _, d := range objects(py.Items(decisions)) {
		kinds[py.Str(d.At("decision"))] = true
		stays = stays && d.S("observed_state") == "running"
	}
	updated := len(kinds) == 2 && kinds["update"]
	waiting := updated && (kinds["pending_approval"] && py.Dict(managers.At(id)).S("observed_state") == "needs_input" ||
		kinds["restart_wait"] && py.Dict(managers.At(id)).S("observed_state") == "missing")
	if waiting || stays {
		return
	}
	delete(kinds, "update")
	what := "stopped"
	if len(kinds) > 0 {
		what = strings.Join(sortedKeys(kinds), ", ")
	}
	key := py.Encode(decisions, py.Format{Item: ", ", Key: ": ", ASCII: true, Sort: true})
	out.Set(id+" "+key, managerHandle(py.Obj("id", id))+" "+what)
}

// attentionDue is when a condition is named next, and how long after that again, in seconds.
type attentionDue struct{ at, gap float64 }

// attentionMessage is the `attention:` message for the keys of attention that are due, or nil. A key is due once it stood
// for grace seconds, and again an hour later, then after twice the time each: the turn it started may have failed too.
// seen carries that between the calls.
func attentionMessage(standing *Obj, seen map[string]attentionDue, now, grace float64) any {
	for key := range seen {
		if !standing.Has(key) {
			delete(seen, key)
		}
	}
	var due []string
	for _, key := range standing.Keys() {
		next, ok := seen[key]
		if !ok {
			next = attentionDue{now + grace, 3600}
			seen[key] = next
		}
		if now >= next.at {
			seen[key] = attentionDue{now + next.gap, next.gap * 2}
			if label := standing.S(key); !slices.Contains(due, label) {
				due = append(due, label)
			}
		}
	}
	if due == nil {
		return nil
	}
	return "attention: " + strings.Join(due, ", ")
}
