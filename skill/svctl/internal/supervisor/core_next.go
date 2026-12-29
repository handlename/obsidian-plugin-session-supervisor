package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const autoCloseReason = "done/user で完了"

var (
	waitingStart = map[string][2]string{
		"en": {"Waiting task ", " can start now: send any message to the supervisor to start it."},
		"ja": {"待機中のタスク ", " を開始できます: supervisor に何かメッセージを送ると開始します。"},
	}
	completionAsk = map[string]string{
		"en": "The work is done: check the grounds in 完了報告 and the results, then set this note to done / user",
		"ja": "作業が完了しました。完了報告の根拠と結果を確認して done / user にしてください",
	}
	// The completion ask of a batch confirmation task (references/queues-batches-prs.md 6.16), around the batch members it covers.
	batchConfirmAsk = map[string][2]string{
		"en": {"Check the results of ", " in 完了報告, then set this note to done / user: those tasks become done / user with it"},
		"ja": {"", " の成果を完了報告で確認して done / user にしてください。これらのタスクもまとめて done / user になります"},
	}
)

func isPushDecision(ua any, worker *Obj) bool {
	action := py.Dict(ua)
	if action.V("follow_up") != nil {
		return false
	}
	description, branch := text(valueOr(action, "description", "")), worker.S("branch")
	return strings.Contains(strings.ToLower(description), "push") && strings.Contains(description, branch)
}

func hasPushDecision(task, worker *Obj) bool {
	return slices.ContainsFunc(listAt(task, "user_actions"), func(ua any) bool { return isPushDecision(ua, worker) })
}

// pushedAtHead reports whether the worker's newest work branch entry is recorded as pushed at its verified head.
func pushedAtHead(task, worker *Obj) bool { return truthyAt(workerBranch(task, worker), "pushed") }

func deletionErrors(current, candidate *Obj) []string {
	var errs problems
	tasks, workers := byID(objectsAt(candidate, "tasks")), byID(objectsAt(candidate, "workers"))
	for _, t := range rowsOf(current, "tasks") {
		if id := t.At("id"); find(tasks, id) == nil {
			errs.add("task %s was removed; tasks leave only by being archived by commit", py.Str(id))
		}
	}
	for _, w := range rowsOf(current, "workers") {
		if truthyAt(w, "session_id") && find(workers, w.At("id")) == nil {
			errs.add("worker %s has a session_id and was removed", py.Str(w.V("id")))
		}
	}
	kept := byID(objects(projects(candidate)))
	for _, p := range objects(projects(current)) {
		id := p.At("id")
		if q := find(kept, id); q == nil {
			errs.add("project %s was removed; projects leave only by being closed", py.Str(id))
		} else if numberAt(q, "last_review_number") < numberAt(p, "last_review_number") {
			errs.add("project %s: last_review_number must not decrease", py.Str(id))
		}
	}
	if numberAt(candidate.O("supervisor"), "last_project_number") < numberAt(py.Dict(current.At("supervisor")), "last_project_number") {
		errs.add("supervisor.last_project_number must not decrease")
	}
	return errs
}

func needsPushDecision(task, w *Obj, workers []*Obj) bool {
	// A push worker of the same task and branch carries the push the decision would decide (consent from an action).
	pushing := slices.ContainsFunc(workers, func(x *Obj) bool {
		return !py.Equal(x.V("id"), w.V("id")) && py.Equal(x.V("task_id"), task.V("id")) && x.S("delivery") == "push_pr" &&
			py.Equal(x.V("branch"), w.V("branch")) && x.S("intended_state") != "terminated"
	})
	return w.S("delivery") == "commit" && !truthyAt(task, "cancel") && w.S("observed_state") != "missing" &&
		!truthyAt(w, "replaced_by") && !noResultIDs(task)[w.S("id")] && !pushedAtHead(task, w) &&
		!pushing && !hasPushDecision(task, w)
}

func transitionErrors(current, candidate *Obj) []string {
	var errs problems
	before := byID(rowsOf(current, "workers"))
	taskList, workers := objectsAt(candidate, "tasks"), objectsAt(candidate, "workers")
	tasks, index := byID(taskList), byID(workers)
	var wasKept []any
	for _, t := range rowsOf(current, "tasks") {
		wasKept = append(wasKept, keptIDs(t)...)
	}
	for _, t := range taskList {
		for _, id := range listAt(t, "kept") {
			if w := find(index, id); !py.In(id, wasKept...) && w != nil && needsPushDecision(t, w, workers) {
				errs.add("worker %s: keeping a commit delivery worker requires a push-decision user_action", py.Str(id))
			}
		}
	}
	for _, w := range workers {
		if w.S("intended_state") != "terminated" {
			continue
		}
		id := w.S("id")
		old := before.O(id)
		if old.S("intended_state") == "terminated" {
			// Already finished with its result recorded (or cancelled): never replaced afterwards.
			if !truthyAt(old, "replaced_by") && truthyAt(w, "replaced_by") {
				errs.add("worker %s: replaced_by cannot be added to a worker already intended terminated", id)
			}
			continue
		}
		// Consent covers terminations the supervisor performs; a terminated or vanished session needs none.
		if !py.In(w.V("observed_state"), "terminated", "missing") && !truthyAt(candidate.O("supervisor"), "termination_consent") {
			errs.add("worker %s: termination requested without supervisor.termination_consent", id)
		}
		// A kept worker got its push decision when it was kept; the user may have resolved it since.
		if !py.In(id, wasKept...) && needsPushDecision(tasks.O(w.S("task_id")), w, workers) {
			errs.add("worker %s: commit delivery termination requires a push-decision user_action", id)
		}
	}
	return append(errs, projectTransitionErrors(current, candidate)...)
}

// projectTransitionErrors: numbers are issued once, so a new P-id or R-id must be above the counter of the current state.
func projectTransitionErrors(current, candidate *Obj) []string {
	var errs problems
	before := byID(objects(projects(current)))
	last := valueOr(py.Dict(current.At("supervisor")), "last_project_number", 0)
	for _, p := range objects(projects(candidate)) {
		id := p.S("id")
		old := before.O(id)
		if n, _ := idNumber(projectIDRE, id); old == nil && n <= number(last) {
			errs.add("project %s: a new project id must be above last_project_number %s", id, py.Str(last))
		}
		manager := p.O("manager")
		if manager.S("intended_state") == "terminated" && old.O("manager").S("intended_state") != "terminated" &&
			!truthyAt(p, "close") && !py.In(manager.V("observed_state"), "terminated", "missing") {
			errs.add("project %s: the manager is terminated only when the project is closed or the session is gone", id)
		}
	}
	tasks := byID(objectsAt(candidate, "tasks"))
	for _, t := range rowsOf(current, "tasks") {
		if now := tasks.O(t.S("id")); now != nil && !py.Equal(now.V("project_id"), t.V("project_id")) {
			errs.add("task %s: project_id must not change", t.S("id"))
		}
	}
	workers := byID(rowsOf(current, "workers"))
	for _, w := range objectsAt(candidate, "workers") {
		rid := orEmpty(w.V("review")).V("id")
		if rid == nil || py.Equal(rid, orEmpty(workers.O(w.S("id")).V("review")).V("id")) {
			continue
		}
		pid := tasks.O(w.S("task_id")).V("project_id")
		limit := valueOr(find(before, pid), "last_review_number", 0)
		if n, _ := idNumber(reviewIDRE, rid); n <= number(limit) {
			errs.add("worker %s: a new review id must be above last_review_number %s of %s", w.S("id"), py.Str(limit), py.Str(pid))
		}
	}
	return errs
}

// consentSource is the user's text a consent without message quotes.
func consentSource(task, consent, overviews *Obj) any {
	if consent.Has("project") {
		requireHashable(consent.V("project"))
		return overviews.V(consent.S("project"))
	}
	if truthyAt(consent, "done_when") {
		return task.V("done_when")
	}
	if consent.Has("subtask") {
		// An @user subtask is work the user does, so it lets no worker push.
		for _, item := range listAt(task, "subtasks") {
			st := py.Dict(item)
			if py.Equal(st.At("id"), consent.V("subtask")) && py.Equal(st.At("assignee"), "agent") {
				return st.At("text")
			}
		}
		return nil
	}
	return task.V("request")
}

// consentRequestErrors: a consent without message must quote its source (consentSource) when given or changed.
func consentRequestErrors(current, candidate *Obj) []string {
	var errs problems
	before, tasks := byID(rowsOf(current, "tasks")), byID(objectsAt(candidate, "tasks"))
	overviews := py.NewObject()
	for _, p := range objects(projects(candidate)) {
		overviews.Set(text(p.At("id")), p.V("overview"))
	}
	for _, w := range objectsAt(candidate, "workers") {
		task := find(tasks, w.At("task_id"))
		consent := orEmpty(task.V("push_consent"))
		if w.S("delivery") != "push_pr" || consent.Has("message") || !truthyAt(consent, "text") ||
			py.Equal(consent, py.Or(before.O(task.S("id")).V("push_consent"), py.NewObject())) {
			continue
		}
		if !contains(py.Or(consentSource(task, consent, overviews), ""), consent.V("text")) {
			errs.add("worker %s%s", py.Str(w.At("id")), consentQuote)
		}
	}
	return errs
}

// consentMessageErrors: a consent given after intake is accepted only while it resolves a pending push decision, or when
// it is the user's own text of an agent action of the task (its request or a follow-up in its thread).
func consentMessageErrors(current, candidate *Obj) []string {
	var errs problems
	before, workers := byID(rowsOf(current, "tasks")), byID(rowsOf(current, "workers"))
	for _, task := range objectsAt(candidate, "tasks") {
		consent := orEmpty(task.V("push_consent"))
		message, old := consent.V("message"), before.O(task.S("id"))
		if message == nil || py.Equal(message, orEmpty(old.V("push_consent")).V("message")) {
			continue
		}
		if old != nil {
			actions := slices.Concat(listAt(task, "agent_actions"), listAt(old, "agent_actions"))
			if slices.ContainsFunc(actions, func(item any) bool {
				action := py.Dict(item)
				return py.Equal(action.V("id"), consent.V("action")) && contains(listOrEmpty(action, "texts"), message)
			}) {
				continue
			}
		}
		var gitWorkers []*Obj
		for _, id := range listAt(old, "worker_ids") {
			if w := find(workers, id); w.S("kind") == "git" {
				gitWorkers = append(gitWorkers, w)
			}
		}
		open := idsOf(objectsAt(task, "user_actions"))
		resolves := slices.ContainsFunc(objectsAt(old, "user_actions"), func(ua *Obj) bool {
			return slices.ContainsFunc(gitWorkers, func(w *Obj) bool { return isPushDecision(ua, w) }) &&
				!py.In(ua.V("id"), open...)
		})
		if !resolves {
			errs.add("task %s: push_consent.message may be set only while resolving a pending push decision", task.S("id"))
		}
	}
	return errs
}

// afterChangeErrors: a task joins or moves in a serial queue only while none of its workers has started.
func afterChangeErrors(current, candidate *Obj) []string {
	var errs problems
	before, workers := byID(rowsOf(current, "tasks")), byID(objectsAt(candidate, "workers"))
	for _, t := range objectsAt(candidate, "tasks") {
		old := before.O(t.S("id"))
		if !truthyAt(t, "after") || old == nil || py.Equal(t.V("after"), old.V("after")) {
			continue
		}
		if slices.ContainsFunc(listAt(t, "worker_ids"), func(id any) bool { return find(workers, id).S("observed_state") != "none" }) {
			errs.add("task %s: after may change only while no worker of the task has started", t.S("id"))
		}
	}
	return errs
}

// batchReviewErrors: once every live member of a batch waits for confirmation, a batch confirmation task must cover them
// (step 3 of 6.16), and the user's confirmation of a batch confirmation task confirms the members it covers that still
// wait (step 5).
func batchReviewErrors(current, state *Obj) []string {
	var errs problems
	before := byID(rowsOf(current, "tasks"))
	list := objectsAt(state, "tasks")
	tasks := byID(list)
	covered := map[string]bool{}
	for _, t := range list {
		if !truthyAt(t, "confirms") {
			continue
		}
		confirms := py.Strings(t.V("confirms"))
		if !truthyAt(t, "confirmed") {
			for _, id := range confirms {
				covered[id] = covered[id] || !truthyAt(t, "cancel")
			}
			continue
		}
		if truthyAt(before.O(t.S("id")), "confirmed") {
			continue
		}
		var left []string
		for _, id := range confirms {
			if m := tasks.O(id); m != nil && !truthyAt(m, "confirmed") && !truthyAt(m, "cancel") && awaitingReview(m) {
				left = append(left, id)
			}
		}
		if left != nil {
			errs.add("the user confirmed batch confirmation task %s: record confirmed on %s too", t.S("id"), strings.Join(left, ", "))
		}
	}
	var keys []string
	batches := map[string][]*Obj{}
	for _, t := range list {
		if truthyAt(t, "batch") && !truthyAt(t, "confirmed") && !truthyAt(t, "cancel") {
			key := t.S("batch")
			if batches[key] == nil {
				keys = append(keys, key)
			}
			batches[key] = append(batches[key], t)
		}
	}
	for _, key := range keys {
		var missing []string
		waiting := true
		for _, t := range batches[key] {
			waiting = waiting && awaitingReview(t)
			if !covered[t.S("id")] {
				missing = append(missing, t.S("id"))
			}
		}
		if waiting && missing != nil {
			errs.add("batch %s is finished: create its batch confirmation task (a task of a new note with confirms "+
				"%s, no workers, and report_set with their results)", key, py.ReprList(missing))
		}
	}
	return errs
}

func waitingStartDescription(taskID any, lang string) string {
	return waitingStart[lang][0] + py.Str(taskID) + waitingStart[lang][1]
}

func isWaitingStart(ua *Obj, taskID any) bool {
	if ua.S("detector") == "start_possible" {
		return true
	}
	requireHashable(ua.V("description"))
	return py.In(ua.V("description"), waitingStartDescription(taskID, "en"), waitingStartDescription(taskID, "ja"))
}

// dropWaitingStartActions: earlier versions asked the user for a message when a waiting task could start; every turn
// starts it now.
func dropWaitingStartActions(state *Obj) {
	for _, task := range objectsAt(state, "tasks") {
		task.Set("user_actions", keep(listAt(task, "user_actions"), func(ua *Obj) bool { return !isWaitingStart(ua, task.V("id")) }))
	}
}

// keep is [x for x in list if ok(x)].
func keep(list []any, ok func(*Obj) bool) []any {
	out := []any{}
	for _, item := range list {
		if ok(py.Dict(item)) {
			out = append(out, item)
		}
	}
	return out
}

// syncCompletionActions: completion is the user's to confirm, so a task whose work is finished keeps an automatic
// completion ask (auto=task_done), which makes it needs_user (the note in progress / user) until the user confirms it
// (confirmed) or more work starts. A task owns its note, so one open ask per task is one per note: extra asks (left by an
// older version, see _restore_displaced_meta) are acked.
func syncCompletionActions(state *Obj, now string) {
	next := nextUANumber(state)
	workers := byID(objectsAt(state, "workers"))
	for _, task := range objectsAt(state, "tasks") {
		actions := listAt(task, "user_actions")
		isAsk := func(ua *Obj) bool { return ua.S("detector") == "task_done" }
		rest := keep(actions, func(ua *Obj) bool { return !isAsk(ua) })
		done := !truthyAt(task, "cancel") && !truthyAt(task, "confirmed") &&
			deriveStatus(task.Copy("user_actions", rest), workers) == "done"
		switch asks := len(actions) - len(rest); {
		case !done:
			task.Set("user_actions", rest)
		case asks > 1:
			first := true
			task.Set("user_actions", keep(actions, func(ua *Obj) bool {
				kept := !isAsk(ua) || first
				first = first && !isAsk(ua)
				return kept
			}))
		case asks == 0:
			lang := noteLang(task.V("request"))
			description := completionAsk[lang]
			if truthyAt(task, "confirms") {
				description = batchConfirmAsk[lang][0] + joinList(task.V("confirms")) + batchConfirmAsk[lang][1]
			}
			task.Set("user_actions", append(rest, py.Obj("id", fmt.Sprintf("UA-%04d", next), "description", description,
				"since", now, "detector", "task_done")))
			next++
		}
	}
}

// endExternalWaits: a user action added while a task waits for someone else is the user's turn, so it ends the recorded
// wait. The completion ask and an action that ends with a PR do not.
func endExternalWaits(current, state *Obj) {
	before := byID(rowsOf(current, "tasks"))
	for _, task := range objectsAt(state, "tasks") {
		old := before.O(task.S("id"))
		if !truthyAt(task, "external_wait") || !py.Equal(old.V("external_wait"), task.V("external_wait")) {
			continue
		}
		known := idsOf(objectsAt(old, "user_actions"))
		for _, ua := range objectsAt(task, "user_actions") {
			if !py.In(ua.V("id"), known...) && !py.In(ua.V("detector"), "task_done", "pr_closed") {
				task.Del("external_wait")
				break
			}
		}
	}
}

// recordRestarts: `manager.restarts` is written only here: the automatic starts (a resume, a replacement's session) in a row.
func recordRestarts(current, state *Obj, now string) {
	before := byID(objects(projects(current)))
	for _, p := range objects(projects(state)) {
		m, old := p.O("manager"), orEmpty(find(before, p.V("id")).V("manager"))
		resumed := truthyAt(m, "resumed_at") && !py.Equal(m.V("resumed_at"), old.V("resumed_at"))
		replaced := truthyAt(m, "session_id") && !py.Equal(m.V("session_id"), old.V("session_id")) && truthyAt(m, "previous_session_ids")
		restarts := listAt(old, "restarts")
		if resumed || replaced {
			t, ok := parseTime(now)
			if !ok && len(restarts) > 0 {
				py.Raise("TypeError", "unsupported operand type(s) for -: 'NoneType' and 'datetime.datetime'")
			}
			restarts = append(slices.Clone(restartRow(old, t)), now)
		}
		m.Del("restarts")
		if len(restarts) > 0 {
			m.Set("restarts", slices.Clone(restarts))
		}
	}
}

// nextState returns the state to write for `candidate`, or a StateError.
func nextState(currentValue, candidateValue any, now string) (*Obj, error) {
	current := py.Dict(currentValue)
	candidate, ok := candidateValue.(*Obj)
	if !ok || !py.Equal(candidate.V("rev"), current.V("rev")) {
		return nil, fail("candidate rev %s does not match current rev %s", py.ReprV(candidate.V("rev")), py.ReprV(current.V("rev")))
	}
	state := py.DeepCopy(candidate).(*Obj)
	if sup := state.O("supervisor"); sup != nil {
		// The Artifact dashboard was removed; a state.json from an older version still carries its record.
		sup.Del("dashboard")
	}
	skip := quarantineRelief(current, state)
	if errs := validate(state, skip); len(errs) > 0 {
		return nil, failLines(errs)
	}
	errs := slices.Concat(deletionErrors(current, state), transitionErrors(current, state), consentRequestErrors(current, state),
		consentMessageErrors(current, state), afterChangeErrors(current, state))
	if len(errs) > 0 {
		return nil, failLines(errs)
	}

	dropWaitingStartActions(state)
	syncCompletionActions(state, now)
	endExternalWaits(current, state)
	recordRestarts(current, state, now)
	if errs := batchReviewErrors(current, state); len(errs) > 0 {
		return nil, failLines(errs)
	}
	workers := byID(objectsAt(state, "workers"))
	doneIDs := map[string]bool{}
	oldStubs, projectIndex := byID(objectsAt(state, "history")), byID(objects(projects(state)))
	history := []any{}
	for _, t := range objectsAt(state, "tasks") {
		t.Set("status", deriveStatus(t, workers))
		if t.S("status") == "done" {
			doneIDs[t.S("id")] = true
			history = append(history, historyStub(t, oldStubs.O(t.S("id")), projectIndex, now))
		}
	}
	slices.Reverse(history)
	history = append(history, keep(state.L("history"), func(s *Obj) bool { return !doneIDs[s.S("id")] })...)
	state.Set("history", history[:min(len(history), historyKeep)])
	state.Set("tasks", keep(state.L("tasks"), func(t *Obj) bool { return !doneIDs[t.S("id")] }))
	state.Set("workers", keep(state.L("workers"), func(w *Obj) bool { return !doneIDs[w.S("task_id")] }))
	if state.Has("projects") {
		// The P-id stays used through last_project_number, so dropping a finished project never frees it.
		referenced := map[string]bool{}
		for _, t := range objectsAt(state, "tasks") {
			referenced[t.S("project_id")] = true
		}
		state.Set("projects", keep(state.L("projects"), func(p *Obj) bool {
			return !truthyAt(p, "close") || !finished(p.O("manager")) || referenced[p.S("id")]
		}))
		autoCloseProjects(state, referenced, now)
		// Re-check what commit itself changed: waiting-start actions and automatic closes.
		if errs := validate(state, skip); len(errs) > 0 {
			return nil, failLines(errs)
		}
	}

	state.Set("rev", number(current.At("rev"))+1)
	state.Set("updated_at", now)
	return state, nil
}

// historyStub is what stays of a finished task. A revived task replaces its old stub; keeping the order makes the last
// group the newest generation.
func historyStub(t, old, projectIndex *Obj, now string) *Obj {
	both := func(key string) []any { return append(slices.Clone(listAt(old, key)), listAt(t, key)...) }
	stub := py.Obj("id", t.V("id"), "title", t.V("title"), "request", t.V("request"), "artifacts", append([]any{}, both("artifacts")...),
		"archived_at", now)
	branches := append(slices.Clone(old.L("branches")), t.L("branches")...)
	for _, field := range []struct {
		key  string
		list []any
	}{{"branches", branches}, {"no_result", both("no_result")}, {"findings", both("findings")}} {
		if len(field.list) > 0 {
			stub.Set(field.key, field.list)
		}
	}
	if truthyAt(t, "investigation") {
		stub.Set("investigation", true)
	}
	if truthyAt(t, "cancel") {
		stub.Set("cancelled", true)
		stub.Set("reason", t.O("cancel").At("reason"))
	}
	if p := find(projectIndex, t.V("project_id")); p != nil {
		stub.Set("project", py.Obj("id", p.V("id"), "name", p.V("name")))
	}
	for _, key := range []string{"proposal", "redos", "uid", "last_artifact_number", "after"} {
		if truthyAt(t, key) {
			stub.Set(key, t.V(key))
		}
	}
	return stub
}

// quarantineRelief is what validate skips for quarantined tasks: the delivery check of workers already intended
// terminated in current, and the url check of follow-up user actions current already has. New terminations are checked in
// full.
func quarantineRelief(current, candidate *Obj) relief {
	var ids []any
	for _, t := range objectsAt(candidate, "tasks") {
		if truthyAt(t, "artifacts_quarantine") {
			requireHashable(t.At("id"))
			ids = append(ids, t.V("id"))
		}
	}
	var skip relief
	for _, w := range objectsAt(current, "workers") {
		requireHashable(w.V("task_id"))
		if py.In(w.V("task_id"), ids...) && w.S("intended_state") == "terminated" {
			skip.workers = append(skip.workers, w.At("id"))
		}
	}
	for _, t := range objectsAt(current, "tasks") {
		requireHashable(t.V("id"))
		if py.In(t.V("id"), ids...) {
			for _, ua := range objectsAt(t, "user_actions") {
				if ua.V("follow_up") != nil {
					requireHashable(ua.V("id"))
					skip.userActions = append(skip.userActions, ua.V("id"))
				}
			}
		}
	}
	return skip
}

// autoCloseProjects: a project the user confirmed as done closes once no live task belongs to it (D-8).
func autoCloseProjects(state *Obj, referenced map[string]bool, now string) {
	for _, p := range objectsAt(state, "projects") {
		if truthyAt(p, "confirmed") && !truthyAt(p, "close") && !referenced[p.S("id")] {
			p.Set("close", py.Obj("at", now, "reason", autoCloseReason))
			p.O("manager").Set("intended_state", "terminated")
			p.Set("user_actions", keep(listAt(p, "user_actions"), func(ua *Obj) bool { return ua.S("detector") != "children_closed" }))
		}
	}
}
