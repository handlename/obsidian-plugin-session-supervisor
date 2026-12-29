package supervisor

import (
	"fmt"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	intendedStates        = []string{"queued", "running", "terminated"}
	observedStates        = []string{"none", "running", "idle", "needs_input", "terminated", "missing"}
	models                = []string{"opus", "sonnet", "haiku"}
	reviewStates          = []string{"requested", "superseded", "rejected", "approved", "waived"}
	managerReportStatuses = []string{"idle", "needs_input"}
	findingKeys           = []string{"worker_id", "session_id", "title", "summary", "message_ref", "at"}
	runtimes              = []string{"herdr", "cloud"}
	cloudSessionRE        = py.Compile(`^session_[A-Za-z0-9]+$`)
	uuidRE                = py.Compile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
	stIDRE                = py.Compile(`^ST-(\d+)$`)
	prURLRE               = py.Compile(`^https?://[^/]+/([^/]+)/([^/]+)/pull/(\d+)/?$`, "i")
	prSeenRE              = py.Compile(`^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$`)
)

// problems collects error lines.
type problems []string

func (p *problems) add(format string, a ...any) { *p = append(*p, fmt.Sprintf(format, a...)) }

func isObject(v any) bool { _, ok := v.(*Obj); return ok }

// listOf reports isinstance(v, list) and all(ok(item) for item in v).
func listOf(v any, ok func(any) bool) bool {
	items, isList := v.([]any)
	if !isList {
		return false
	}
	for _, item := range items {
		if !ok(item) {
			return false
		}
	}
	return true
}

func isString(v any) bool { _, ok := v.(string); return ok }

// optional reports whether o has no key, or a value that is ok.
func optional(o *Obj, key string, ok func(any) bool) bool { return !o.Has(key) || ok(o.V(key)) }

func stringOrNil(v any) bool { return v == nil || isString(v) }

func isTrue(v any) bool { b, ok := v.(bool); return ok && b }

func hasAny(o *Obj, keys ...string) bool {
	for _, key := range keys {
		if o.Has(key) {
			return true
		}
	}
	return false
}

// shapeErrors are type checks that let the remaining validation index fields safely.
func shapeErrors(state *Obj) []string {
	var errs problems
	if consent := state.O("supervisor").V("termination_consent"); consent != nil && !isObject(consent) {
		errs.add("supervisor.termination_consent must be an object or null")
	}
	for _, key := range []string{"tasks", "workers", "history"} {
		for i, item := range state.L(key) {
			if o, ok := item.(*Obj); !ok {
				errs.add("%s[%d] must be an object", key, i)
			} else if !isString(o.V("id")) {
				errs.add("%s[%d].id must be a string", key, i)
			}
		}
	}
	if errs != nil {
		return errs
	}
	tasks, stubs, workers := objectsAt(state, "tasks"), objectsAt(state, "history"), objectsAt(state, "workers")
	for _, t := range tasks {
		errs = append(errs, ownerShapeErrors("task "+t.S("id"), t, "user_actions", "artifacts")...)
	}
	for _, s := range stubs {
		errs = append(errs, ownerShapeErrors("history "+s.S("id"), s, "artifacts")...)
	}
	for _, s := range stubs {
		if !stringOrNil(s.V("request")) {
			errs.add("history %s: request must be a string", s.S("id"))
		}
	}
	for _, t := range tasks {
		errs = append(errs, taskShapeErrors(t)...)
	}
	errs = append(errs, afterErrors(tasks)...)
	errs = append(errs, batchErrors(tasks)...)
	for _, w := range workers {
		id := w.S("id")
		for _, key := range []string{"task_id", "cwd"} {
			if !isString(w.V(key)) {
				errs.add("worker %s: %s must be a string", id, key)
			}
		}
		if !stringOrNil(w.V("replaced_by")) {
			errs.add("worker %s: replaced_by must be a string", id)
		}
		if model := w.V("model"); model != nil && !py.InStrings(model, models) {
			errs.add("worker %s: model must be one of %s", id, strings.Join(models, ", "))
		}
		if !optional(w, "continues", nonnegInt) {
			errs.add("worker %s: continues must be a non-negative integer", id)
		}
	}
	errs = append(errs, projectShapeErrors(state)...)
	if errs != nil {
		return errs
	}
	if !listOf(uaIDs(state), isString) {
		errs.add("user_action ids must be strings")
	}
	for _, t := range tasks {
		for _, ua := range objectsAt(t, "user_actions") {
			if followUp := ua.V("follow_up"); followUp != nil && !isObject(followUp) {
				errs.add("task %s: user_action %s follow_up must be an object or absent", t.S("id"), py.Str(ua.V("id")))
			}
			if ua.Has("proposal") {
				errs.add("task %s: user_action %s proposal belongs to a project user action", t.S("id"), py.Str(ua.V("id")))
			}
		}
	}
	return errs
}

func ownerShapeErrors(prefix string, owner *Obj, keys ...string) []string {
	var errs problems
	for _, key := range keys {
		if !optional(owner, key, func(v any) bool { return listOf(v, isObject) }) {
			errs.add("%s: %s must be a list of objects", prefix, key)
		}
	}
	if owner.Has("followups") {
		errs.add("%s: followups was removed in schema_version %d; use agent_actions (AA-NNNN)", prefix, schemaVersion)
	}
	entries := func(keys ...string) func(any) bool {
		return func(v any) bool { return listOf(v, func(item any) bool { return fieldsOK(item, keys...) }) }
	}
	if !optional(owner, "no_result", entries("worker_id", "summary", "at")) {
		errs.add("%s: no_result must be a list of {worker_id, summary, at} with non-empty strings", prefix)
	}
	if !optional(owner, "findings", entries(findingKeys...)) {
		errs.add("%s: findings must be a list of {%s} with non-empty strings", prefix, strings.Join(findingKeys, ", "))
	}
	if !optional(owner, "investigation", isTrue) {
		errs.add("%s: investigation must be true when present", prefix)
	}
	return errs
}

func taskShapeErrors(t *Obj) []string {
	var errs problems
	prefix := "task " + t.S("id")
	if !optional(t, "worker_ids", func(v any) bool { return listOf(v, isString) }) {
		errs.add("%s: worker_ids must be a list of strings", prefix)
	}
	if consent := t.V("push_consent"); consent != nil {
		if problem := consentProblem(consent, t); problem != "" {
			errs.add("%s: push_consent%s", prefix, problem)
		}
	}
	if cancel := t.V("cancel"); cancel != nil && !fieldsOK(cancel, "at", "reason") {
		errs.add("%s: cancel must be null or {at, reason} with non-empty strings", prefix)
	}
	if derived := t.V("derived_from"); derived != nil && !fieldsOK(derived, "task_id", "context") {
		errs.add("%s: derived_from must be {task_id, context} with non-empty strings", prefix)
	}
	errs = append(errs, prCommentWatchErrors(t)...)
	errs = append(errs, prCIErrors(t)...)
	return append(errs, prConflictErrors(t)...)
}

func consentProblem(v any, task *Obj) string {
	consent, ok := v.(*Obj)
	switch {
	case !ok:
		return " must be an object or null"
	case consent.Has("message") && !isStr(consent.V("message")):
		return ".message must be a non-empty string when present"
	case consent.Has("action") && !(strings.HasPrefix(consent.S("action"), "AA-") && matches(uaIDRE, consent.V("action")) && consent.Has("message")):
		return ".action must be an AA-NNNN id, with message"
	case consent.Has("project") && (!isStr(consent.V("project")) || !py.Equal(consent.V("project"), task.V("project_id")) || consent.Has("message")):
		return ".project must be the task's project_id, without message"
	case consent.Has("done_when") && (!isTrue(consent.V("done_when")) || hasAny(consent, "message", "project", "subtask")):
		return ".done_when must be true, without message, project, or subtask"
	case consent.Has("subtask") && (!matches(stIDRE, consent.V("subtask")) || hasAny(consent, "message", "project")):
		return ".subtask must be an ST-NNNN id, without message or project"
	}
	return ""
}

// prMapOK reports whether v maps PR urls to values that are ok.
func prMapOK(v any, ok func(any) bool) bool {
	o, isObj := v.(*Obj)
	if !isObj {
		return false
	}
	for _, url := range o.Keys() {
		if prURLRE.Match(url) == nil || !ok(o.V(url)) {
			return false
		}
	}
	return true
}

func prCommentWatchErrors(task *Obj) []string {
	var errs problems
	if !py.In(task.V("pr_comment_watch"), nil, false) {
		errs.add("task %s: pr_comment_watch must be false or absent", py.Str(task.At("id")))
	}
	if seen := task.V("pr_comments_seen"); seen != nil && !prMapOK(seen, func(mark any) bool { return matches(prSeenRE, mark) }) {
		errs.add("task %s: pr_comments_seen must map PR urls to a time YYYY-MM-DDTHH:MM:SSZ", py.Str(task.At("id")))
	}
	return errs
}

func prCIErrors(task *Obj) []string {
	ci := task.V("pr_ci")
	if ci == nil || prMapOK(ci, func(rec any) bool {
		return fieldsOK(rec, "head", "at") && nonnegInt(rec.(*Obj).V("tries"))
	}) {
		return nil
	}
	return []string{fmt.Sprintf("task %s: pr_ci must map PR urls to {head, at, tries} with tries a non-negative integer", py.Str(task.At("id")))}
}

func prConflictErrors(task *Obj) []string {
	conflicts := task.V("pr_conflict")
	if conflicts == nil || prMapOK(conflicts, func(rec any) bool { return fieldsOK(rec, "head", "base") }) {
		return nil
	}
	return []string{fmt.Sprintf("task %s: pr_conflict must map PR urls to {head, base}", py.Str(task.At("id")))}
}

func reviewShapeErrors(prefix string, v any) []string {
	review, ok := v.(*Obj)
	if !ok {
		return []string{prefix + ": review must be an object"}
	}
	var errs problems
	state := review.V("state")
	if _, ok := idNumber(reviewIDRE, review.V("id")); !ok {
		errs.add("%s: review.id must be R-NNNN", prefix)
	}
	if !py.InStrings(state, reviewStates) {
		errs.add("%s: review.state must be one of %s", prefix, py.ReprList(reviewStates))
	}
	if !isStr(review.V("at")) {
		errs.add("%s: review.at must be a non-empty string", prefix)
	}
	if py.In(state, "requested", "superseded", "rejected", "approved") && !isStr(review.V("message_ref")) {
		errs.add("%s: %s review requires message_ref", prefix, state)
	}
	if py.Equal(state, "waived") && !isStr(review.V("reason")) {
		errs.add("%s: waived review requires reason", prefix)
	}
	for _, key := range []string{"message_ref", "ref", "reason", "stale_notified"} {
		if !stringOrNil(review.V(key)) {
			errs.add("%s: review.%s must be a string", prefix, key)
		}
	}
	if pending := review.V("pending_verdict"); pending != nil {
		if !fieldsOK(pending, "message_ref", "at") || pending.(*Obj).S("verdict") != "approve" {
			errs.add("%s: review.pending_verdict must be {verdict: approve, message_ref, at}", prefix)
		} else if !py.Equal(state, "requested") || !py.Equal(pending.(*Obj).V("message_ref"), review.V("message_ref")) {
			errs.add("%s: review.pending_verdict is allowed only on a requested review with the same message_ref", prefix)
		}
	}
	return errs
}

// runtimeErrors checks a session: a herdr one is the hc terminal named `handle` running claude with the uuid `session_id`.
func runtimeErrors(prefix string, o *Obj, handle string) []string {
	runtime := o.V("runtime")
	if runtime == nil {
		return nil
	}
	if !py.InStrings(runtime, runtimes) {
		return []string{fmt.Sprintf("%s: runtime must be one of %s, got %s", prefix, py.ReprList(runtimes), py.ReprV(runtime))}
	}
	var errs problems
	id := o.V("session_id")
	switch {
	case id == nil:
	case runtime == "cloud":
		if !matches(cloudSessionRE, id) {
			errs.add("%s: a cloud session_id must be session_<id> or null, got %s", prefix, py.ReprV(id))
		}
	case !matches(uuidRE, id):
		errs.add("%s: a herdr session_id must be a lowercase uuid or null, got %s", prefix, py.ReprV(id))
	}
	if !py.Equal(o.V("handle"), handle) {
		errs.add("%s: a %s handle must be %s, got %s", prefix, runtime, py.Repr(handle), py.ReprV(o.V("handle")))
	}
	return errs
}

func managerShapeErrors(prefix string, m, project *Obj) []string {
	errs := problems(runtimeErrors(prefix+": manager", m, managerHandle(project)))
	if m.S("runtime") == "cloud" {
		errs.add("%s: manager: a manager runs only in Herdr (runtime 'herdr')", prefix)
	}
	for _, key := range []string{"session_id", "started_by", "handle", "observed_at", "resumed_at"} {
		if !stringOrNil(m.V(key)) {
			errs.add("%s: manager.%s must be a string or null", prefix, key)
		}
	}
	if !isStr(m.V("title")) {
		errs.add("%s: manager.title must be a non-empty string", prefix)
	}
	if !py.InStrings(m.V("intended_state"), intendedStates) {
		errs.add("%s: manager has invalid intended_state %s", prefix, py.ReprV(m.V("intended_state")))
	}
	if !py.InStrings(m.V("observed_state"), observedStates) {
		errs.add("%s: manager has invalid observed_state %s", prefix, py.ReprV(m.V("observed_state")))
	}
	if model := m.V("model"); model != nil && !py.InStrings(model, models) {
		errs.add("%s: manager.model must be one of %s", prefix, strings.Join(models, ", "))
	}
	if !optional(m, "previous_session_ids", func(v any) bool { return listOf(v, isStr) }) {
		errs.add("%s: manager.previous_session_ids must be a list of strings", prefix)
	}
	if !optional(m, "replacements", nonnegInt) {
		errs.add("%s: manager.replacements must be a non-negative integer", prefix)
	}
	isTime := func(v any) bool { _, ok := parseTime(v); return ok }
	if !optional(m, "restarts", func(v any) bool { return listOf(v, isTime) }) {
		errs.add("%s: manager.restarts must be a list of ISO times", prefix)
	}
	if v := m.V("last_report"); v != nil {
		report, _ := v.(*Obj)
		var ok bool
		if report.S("status") == "unparsed" {
			ok = fieldsOK(v, "message_ref", "error", "at")
		} else {
			ok = py.InStrings(report.V("status"), managerReportStatuses) && fieldsOK(v, "message_ref", "at") && isString(report.V("summary"))
		}
		if !ok {
			errs.add("%s: manager.last_report must be null, {message_ref, status (idle | needs_input), summary, at} "+
				"or {message_ref, status: unparsed, error, at}", prefix)
		}
	}
	return errs
}

func projectShapeErrors(state *Obj) []string {
	var errs problems
	if !optional(state.O("supervisor"), "last_project_number", nonnegInt) {
		errs.add("supervisor.last_project_number must be a non-negative integer")
	}
	if state.Has("projects") {
		if _, ok := state.V("projects").([]any); !ok {
			errs.add("projects must be a list")
			return errs
		}
	}
	for i, item := range projects(state) {
		p, _ := item.(*Obj)
		if _, ok := idNumber(projectIDRE, p.V("id")); !ok {
			errs.add("projects[%d] must be an object with an id P-NNNN", i)
			continue
		}
		errs = append(errs, oneProjectShapeErrors(p)...)
	}
	owner := func(prefix string, o *Obj) {
		if !stringOrNil(o.V("project_id")) {
			errs.add("%s: project_id must be a string", prefix)
		}
		if o.Has("proposal") && !fieldsOK(o.V("proposal"), "title", "text", "from", "message_ref") {
			errs.add("%s: proposal must be {title, text, from, message_ref} with non-empty strings", prefix)
		}
		if !optional(o, "redos", redosOK) {
			errs.add("%s: redos must be a list of {text, at, from, review_id?} with non-empty strings", prefix)
		}
	}
	for _, t := range objectsAt(state, "tasks") {
		owner("task "+t.S("id"), t)
	}
	stubs := objectsAt(state, "history")
	for _, s := range stubs {
		owner("history "+s.S("id"), s)
	}
	for _, s := range stubs {
		if s.Has("project") && !fieldsOK(s.V("project"), "id", "name") {
			errs.add("history %s: project must be {id, name}", s.S("id"))
		}
	}
	for _, w := range objectsAt(state, "workers") {
		if w.Has("review") {
			errs = append(errs, reviewShapeErrors("worker "+w.S("id"), w.V("review"))...)
		}
		if since := w.V("awaiting_since"); since != nil && !isStr(since) {
			errs.add("worker %s: awaiting_since must be a non-empty string", w.S("id"))
		}
	}
	return errs
}

func redosOK(v any) bool {
	return listOf(v, func(r any) bool {
		if !fieldsOK(r, "text", "at", "from") {
			return false
		}
		review := r.(*Obj).V("review_id")
		return review == nil || isStr(review)
	})
}

func oneProjectShapeErrors(p *Obj) []string {
	var errs problems
	prefix := "project " + p.S("id")
	if !isStr(p.V("name")) {
		errs.add("%s: name must be a non-empty string", prefix)
	}
	// A project delegated from a note without a context document waits for the user's answer (ask answer).
	asking := false
	for _, item := range p.L("user_actions") {
		ua, _ := item.(*Obj)
		asking = asking || truthyAt(ua, "needs_answer")
	}
	if url := p.V("context_doc_url"); !isHTTPURL(url) && !(url == nil && asking) {
		errs.add("%s: context_doc_url must be http(s)", prefix)
	}
	if !strings.HasPrefix(p.S("dir"), "/") {
		errs.add("%s: dir must be an absolute path", prefix)
	}
	if !isStr(p.V("created_at")) {
		errs.add("%s: created_at must be a non-empty string", prefix)
	}
	if !nonnegInt(p.V("last_review_number")) {
		errs.add("%s: last_review_number must be a non-negative integer", prefix)
	}
	if p.V("close") != nil && !fieldsOK(p.V("close"), "at", "reason") {
		errs.add("%s: close must be null or {at, reason} with non-empty strings", prefix)
	}
	if !optional(p, "user_actions", func(v any) bool { return listOf(v, isObject) }) {
		errs.add("%s: user_actions must be a list of objects", prefix)
	} else {
		for _, ua := range objectsAt(p, "user_actions") {
			if !isStr(ua.V("id")) || !isStr(ua.V("description")) {
				errs.add("%s: user_action requires id and a description string", prefix)
			}
			if ua.Has("proposal") && !fieldsOK(ua.V("proposal"), "title", "text", "message_ref") {
				errs.add("%s: user_action %s proposal must be {title, text, message_ref} with non-empty strings", prefix, py.Str(ua.V("id")))
			}
			if ua.Has("follow_up") {
				errs.add("%s: user_action %s follow_up belongs to a task user action", prefix, py.Str(ua.V("id")))
			}
		}
	}
	if manager, ok := p.V("manager").(*Obj); ok {
		return append(errs, managerShapeErrors(prefix, manager, p)...)
	}
	errs.add("%s: manager must be an object", prefix)
	return errs
}

func batchErrors(tasks []*Obj) []string {
	var errs problems
	index := byID(tasks)
	for _, t := range tasks {
		id := t.S("id")
		if batch := t.V("batch"); batch != nil && !matches(taskIDRE, batch) {
			errs.add("task %s: batch must be the T-id of the first task of the batch", id)
		}
		v := t.V("confirms")
		if v == nil {
			continue
		}
		confirms, ok := v.([]any)
		if ok = ok && len(confirms) > 0; ok {
			for _, r := range confirms {
				requireHashable(r)
			}
			for i, r := range confirms {
				ok = ok && !py.In(r, confirms[:i]...) && matches(taskIDRE, r) && r != id
			}
		}
		if !ok {
			errs.add("task %s: confirms must be a non-empty list of distinct T-ids of other tasks", id)
			continue
		}
		nested := false
		for _, r := range confirms {
			nested = nested || truthyAt(find(index, r), "confirms")
		}
		if truthyAt(t, "batch") {
			errs.add("task %s: a batch confirmation task has no batch", id)
		} else if nested {
			errs.add("task %s: confirms must not name a batch confirmation task", id)
		}
	}
	return errs
}

func afterErrors(tasks []*Obj) []string {
	var errs problems
	index := byID(tasks)
	for _, t := range tasks {
		id, after := t.S("id"), t.V("after")
		if after == nil {
			continue
		}
		if !matches(taskIDRE, after) || after == id {
			errs.add("task %s: after must be the T-id of another task", id)
			continue
		}
		seen, cur := []any{id}, after
		for next := find(index, cur); next != nil && !py.In(cur, seen...); next = find(index, cur) {
			seen = append(seen, cur)
			cur = next.V("after")
		}
		if py.Equal(cur, id) {
			errs.add("task %s: after must not form a cycle", id)
		}
	}
	return errs
}
