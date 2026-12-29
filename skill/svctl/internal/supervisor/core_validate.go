package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	readActionPrefix = "Read the result of w-"
	consentQuote     = ": push_pr requires push_consent.text quoted from push_consent.message when present, " +
		"else from the ## 概要 of the project named by push_consent.project, the ## 完了条件 of the task with " +
		"push_consent.done_when, the @agent subtask named by push_consent.subtask, else from the task request"
)

var (
	kinds            = []string{"git", "non-git"}
	deliveries       = []string{"push_pr", "commit", "files"}
	taskStatuses     = []string{"needs_user", "running", "waiting", "done"}
	artifactKinds    = []string{"branch", "commit", "pr", "ci", "file", "doc", "explainer"}
	reportStatuses   = []string{"done", "in_progress", "needs_input", "blocked", "failed", "awaiting_manager"}
	criterionResults = []string{"met", "not_met", "user_check"}
	pageExts         = []string{".html", ".md"}
	// Characters a wiki link cannot hold in its path.
	wikiLinkBadRE  = py.Compile(`[\[\]|#^<>%\\:\x00-\x1f]`)
	labelBadRE     = py.Compile(`[\[\]|<>\x00-\x1f]`)
	followUpRuleRE = py.Compile(`^[a-z0-9][a-z0-9-]{0,31}$`)
	followUpClose  = []string{"pr_closed", "manual"}
)

// cwds are the directories a file may lie in; nil accepts any.
func validateArtifact(prefix string, artifact any, cwds []any) []string {
	a := py.Dict(artifact)
	if !py.InStrings(a.V("kind"), artifactKinds) {
		return []string{fmt.Sprintf("%s: unknown kind %s", prefix, py.ReprV(a.V("kind")))}
	}
	var errs problems
	kind, url := a.S("kind"), a.V("url")
	path, isPath := a.V("path").(string)
	switch kind {
	case "pr", "ci", "doc":
		if !isHTTPURL(url) {
			errs.add("%s: %s requires an http(s) url", prefix, kind)
		}
		if kind == "doc" && a.Has("path") {
			errs.add("%s: doc must not have path", prefix)
		}
	case "branch", "commit":
		if !truthyAt(a, "ref") {
			errs.add("%s: %s requires ref", prefix, kind)
		}
		if url != nil && !isHTTPURL(url) {
			errs.add("%s: url must be http(s)", prefix)
		}
	case "explainer":
		if a.Has("url") {
			errs.add("%s: explainer must not have url", prefix)
		}
		isPage := slices.ContainsFunc(pageExts, func(ext string) bool { return strings.HasSuffix(strings.ToLower(path), ext) })
		if !vaultRelative(path) || !isPage || wikiLinkBadRE.Test(path) {
			errs.add("%s: explainer requires the vault-relative path of an explainer page (%s)", prefix, strings.Join(pageExts, ", "))
		}
		if labelBadRE.Test(py.Str(py.Or(a.V("label"), ""))) {
			errs.add("%s: explainer label must not contain [ ] | < > or control characters", prefix)
		}
	case "file":
		if a.Has("url") {
			errs.add("%s: file must not have url", prefix)
		}
		if !isPath || !strings.HasPrefix(path, "/") {
			errs.add("%s: file requires an absolute path", prefix)
		} else if cwds != nil && !slices.ContainsFunc(cwds, func(cwd any) bool { return locations.Under(path, text(cwd)) }) {
			errs.add("%s: file path is outside the worker cwd", prefix)
		}
	}
	return errs
}

func validateLastReport(prefix string, v any) []string {
	if v == nil {
		return nil
	}
	report, ok := v.(*Obj)
	if !ok {
		return []string{prefix + ": last_report must be an object or null"}
	}
	var errs problems
	if !truthyAt(report, "message_ref") {
		errs.add("%s: last_report requires message_ref", prefix)
	}
	status := report.V("status")
	switch {
	case py.Equal(status, "unparsed"):
		for _, key := range []string{"error", "at"} {
			if !truthyAt(report, key) {
				errs.add("%s: unparsed last_report requires %s", prefix, key)
			}
		}
	case py.InStrings(status, reportStatuses):
		for _, key := range []string{"summary", "next_action"} {
			if !isString(report.V(key)) {
				errs.add("%s: last_report requires %s", prefix, key)
			}
		}
	default:
		errs.add("%s: last_report has invalid status %s", prefix, py.ReprV(status))
	}
	if !optional(report, "criteria", func(v any) bool {
		return listOf(v, func(c any) bool { return criterionProblem(c) == nil })
	}) {
		errs.add("%s: last_report.criteria must be a list of {text, result, evidence} of a verified done "+
			"(result met or user_check, no empty text or evidence)", prefix)
	}
	return errs
}

// criterionProblem is why an entry of `criteria` does not settle its done criterion, or nil.
func criterionProblem(entry any) any {
	c, _ := entry.(*Obj)
	switch {
	case py.Strip(c.S("text")) == "":
		return "has no text"
	case !py.InStrings(c.V("result"), criterionResults):
		return fmt.Sprintf("has the result %s, not one of %s", py.ReprV(c.V("result")), strings.Join(criterionResults, ", "))
	case c.S("result") == "not_met":
		return "is reported as not_met"
	case py.Strip(c.S("evidence")) == "":
		return "has no evidence"
	}
	return nil
}

// keptErrors: a kept worker is a live session whose latest done is verified and recorded, kept for follow-ups until the
// task is confirmed (references/turn-end.md 6.3 step 6).
func keptErrors(prefix string, task, workers *Obj) []string {
	if !task.Has("kept") {
		return nil
	}
	kept, ok := task.V("kept").([]any)
	if !ok {
		return []string{prefix + ": kept must be a list of worker ids"}
	}
	var errs problems
	for i, id := range kept {
		w := find(workers, id)
		// Not checked yet: it may be of any type, and raises only where it is read.
		report, review := w.V("last_report"), orEmpty(w.V("review"))
		reviewOK := !truthyAt(task, "project_id") || review.S("state") == "waived" ||
			review.S("state") == "approved" && py.Equal(review.V("message_ref"), orEmpty(report).V("message_ref"))
		name, _ := id.(string)
		recorded := noResultIDs(task)[name] || deliveryArtifactsOK(w.V("delivery"), task)
		if py.In(id, kept[:i]...) || !py.Equal(w.V("task_id"), task.V("id")) || w.S("intended_state") != "running" ||
			!py.In(w.V("observed_state"), "running", "idle", "needs_input") || truthyAt(w, "replaced_by") ||
			orEmpty(report).S("status") != "done" || !recorded || !reviewOK {
			errs.add("%s: kept %s needs a live worker of the task whose latest report is a "+
				"recorded done (artifacts or no_result; an approved or waived review on a project task), once", prefix, py.Str(id))
		}
	}
	return errs
}

func branchesErrors(prefix string, task *Obj) []string {
	v := task.V("branches")
	if v == nil {
		return nil
	}
	branches, ok := v.([]any)
	if !ok {
		return []string{prefix + ": branches must be a list"}
	}
	var errs problems
	for i, item := range branches {
		b, _ := item.(*Obj)
		dir, branch, _ := strings.Cut(b.S("ref"), "#")
		ok := branch != "" && strings.HasPrefix(py.ExpandUser(dir), "/") && isStr(b.V("head")) &&
			optional(b, "pushed", func(v any) bool { _, ok := v.(bool); return ok })
		if ok {
			ok = !slices.ContainsFunc(b.Keys(), func(key string) bool { return key != "ref" && key != "head" && key != "pushed" })
		}
		if !ok {
			errs.add("%s: branches[%d] must be {ref: <absolute cwd>#<branch>, head: <sha>, pushed?: bool}", prefix, i)
		}
	}
	return errs
}

func followUpErrors(prefix string, task *Obj, relieved []any) []string {
	var errs problems
	urls := prURLs(task)
	seen := map[[2]string]bool{}
	for _, ua := range objectsAt(task, "user_actions") {
		if ua.V("follow_up") == nil {
			continue
		}
		followUp := py.Dict(ua.V("follow_up"))
		where := fmt.Sprintf("%s: user_action %s follow_up", prefix, py.Str(ua.V("id")))
		rule, isRule := followUp.V("rule").(string)
		url, isURL := followUp.V("url").(string)
		if !isRule || followUpRuleRE.Match(rule) == nil {
			errs.add("%s.rule must be a rule id (lowercase letters, digits and '-', up to 32 characters)", where)
		}
		if !py.InStrings(followUp.V("close_on"), followUpClose) {
			errs.add("%s.close_on must be one of %s", where, py.ReprList(followUpClose))
		}
		if !isHTTPURL(url) {
			errs.add("%s.url must be http(s)", where)
		} else if !slices.Contains(urls, url) && !py.In(ua.V("id"), relieved...) {
			errs.add("%s.url %s is not a pr artifact of the task (remove the follow-up when its pr artifact is replaced)", where, url)
		}
		if !isStr(ua.V("since")) {
			errs.add("%s requires a non-empty since", where)
		}
		requireHashable(followUp.V("rule"))
		requireHashable(followUp.V("url"))
		if isRule && isURL {
			key := [2]string{rule, url}
			if seen[key] {
				errs.add("%s duplicates rule %s for %s", where, py.Repr(rule), url)
			}
			seen[key] = true
		}
	}
	return errs
}

// relief is what validate skips for quarantined tasks (3.9): the delivery check of workers and the url check of
// follow-up user actions.
type relief struct{ workers, userActions []any }

func duplicates(ids []any) []string {
	seen, dupes := map[string]bool{}, map[string]bool{}
	for _, id := range ids {
		id := id.(string)
		dupes[id] = dupes[id] || seen[id]
		seen[id] = true
	}
	for id, dupe := range dupes {
		if !dupe {
			delete(dupes, id)
		}
	}
	return sortedKeys(dupes)
}

func idsOf(list []*Obj) []any {
	ids := make([]any, len(list))
	for i, o := range list {
		ids[i] = o.V("id")
	}
	return ids
}

// validate checks the single-state invariants of a joined domain view and returns the error lines.
func validate(v any, skip relief) []string {
	state, ok := v.(*Obj)
	if !ok {
		return []string{"state must be an object"}
	}
	var errs problems
	if !py.Equal(state.V("schema_version"), schemaVersion) {
		errs.add("schema_version must be %d", schemaVersion)
	}
	if _, isBool := state.V("rev").(bool); !isBool && !nonnegInt(state.V("rev")) {
		errs.add("rev must be a non-negative integer")
	}
	for _, key := range []string{"tasks", "workers", "history"} {
		if _, ok := state.V(key).([]any); !ok {
			errs.add("%s must be a list", key)
		}
	}
	if _, ok := state.O("supervisor").V("session_ids").([]any); !ok {
		errs.add("supervisor.session_ids must be a list")
	}
	if errs != nil {
		return errs
	}
	if errs := shapeErrors(state); len(errs) > 0 {
		return errs
	}

	tasks, workers, stubs := objectsAt(state, "tasks"), objectsAt(state, "workers"), objectsAt(state, "history")
	for _, group := range []struct {
		label string
		ids   []any
	}{{"task", idsOf(tasks)}, {"worker", idsOf(workers)}, {"user_action", uaIDs(state)}} {
		if dupes := duplicates(group.ids); len(dupes) > 0 {
			errs.add("duplicate %s ids: %s", group.label, py.ReprList(dupes))
		}
	}
	taskIndex, workerIndex, stubIndex := byID(tasks), byID(workers), byID(stubs)
	for _, task := range tasks {
		errs = append(errs, taskErrors(task, workers, workerIndex, stubIndex, skip)...)
	}

	type occupant struct{ cwd, id string }
	var occupants []occupant
	for _, w := range workers {
		lines, usable := workerErrors(w, taskIndex, skip)
		errs = append(errs, lines...)
		if usable && occupiesCwd(w) {
			occupants = append(occupants, occupant{locations.Real(w.S("cwd")), w.S("id")})
		}
	}
	for i, a := range occupants {
		for _, b := range occupants[i+1:] {
			if cwdsOverlap(a.cwd, b.cwd) {
				where := a.cwd
				if a.cwd != b.cwd {
					where = fmt.Sprintf("%s / %s (nested)", a.cwd, b.cwd)
				}
				errs.add("non-git cwd %s is held by more than one worker: %s", where, py.ReprList([]string{a.id, b.id}))
			}
		}
	}
	for _, w := range workers {
		errs = append(errs, replacementErrors(w, workerIndex)...)
	}
	for _, stub := range stubs {
		prefix := "history " + stub.S("id")
		for i, artifact := range listAt(stub, "artifacts") {
			errs = append(errs, validateArtifact(fmt.Sprintf("%s artifact[%d]", prefix, i), artifact, nil)...)
		}
		errs = append(errs, branchesErrors(prefix, stub)...)
	}
	return append(errs, projectErrors(state, taskIndex)...)
}

func taskErrors(task *Obj, workers []*Obj, workerIndex, stubIndex *Obj, skip relief) []string {
	var errs problems
	id := task.S("id")
	prefix := "task " + id
	if status := task.V("status"); status != nil && !py.InStrings(status, taskStatuses) {
		errs.add("%s: invalid status %s", prefix, py.ReprV(status))
	}
	workerIDs, actions := py.Strings(listOrEmpty(task, "worker_ids")), objectsAt(task, "user_actions")
	// A task waiting for the user's answer to where it should run has no worker yet. A cancelled one may have none left:
	// commit records it in history. A batch confirmation task (6.16) has no work of its own.
	if len(workerIDs) == 0 && !truthyAt(task, "cancel") && !truthyAt(task, "confirms") &&
		!slices.ContainsFunc(actions, func(ua *Obj) bool { return truthyAt(ua, "needs_answer") }) {
		errs.add("%s: worker_ids must not be empty", prefix)
	}
	for _, wid := range workerIDs {
		if w := workerIndex.O(wid); w == nil || w.S("task_id") != id {
			errs.add("%s: worker %s does not point back to the task", prefix, wid)
		}
	}
	for _, ua := range actions {
		if !truthyAt(ua, "id") || !isStr(ua.V("description")) {
			errs.add("%s: user_action requires id and a description string", prefix)
		} else if strings.HasPrefix(ua.S("description"), readActionPrefix) {
			errs.add("%s: user_action %s asks to read a held worker's result, which was removed after "+
				"version 0.3.0; ack it, and put the worker in kept", prefix, ua.S("id"))
		}
	}
	errs = append(errs, followUpErrors(prefix, task, skip.userActions)...)
	if truthyAt(task, "cancel") {
		for _, wid := range workerIDs {
			if workerIndex.O(wid).S("intended_state") == "running" {
				errs.add("%s: cancelled but worker %s is still intended running", prefix, wid)
			}
		}
	}
	// A no_result entry exempts its worker from delivery artifacts, so it must stay tied to that finished or kept worker.
	seen := map[string]bool{}
	for _, entry := range objectsAt(task, "no_result") {
		wid := entry.S("worker_id")
		w := workerIndex.O(wid)
		if seen[wid] || w == nil || w.S("task_id") != id ||
			w.S("intended_state") != "terminated" && !contains(valueOr(task, "kept", []any{}), wid) || truthyAt(w, "replaced_by") {
			errs.add("%s: no_result %s must name a terminated, non-replaced worker of the task once", prefix, wid)
		}
		seen[wid] = true
	}
	seen = map[string]bool{}
	for _, entry := range objectsAt(task, "findings") {
		wid := entry.S("worker_id")
		w := workerIndex.O(wid)
		if seen[wid] || !truthyAt(task, "investigation") || w == nil || w.S("task_id") != id ||
			!py.Equal(w.V("session_id"), entry.V("session_id")) {
			errs.add("%s: findings %s must name a worker of an investigation task by its session_id, once", prefix, wid)
		}
		seen[wid] = true
	}
	errs = append(errs, keptErrors(prefix, task, workerIndex)...)
	cwds := []any{}
	for _, w := range workers {
		if w.S("task_id") == id && w.S("cwd") != "" {
			cwds = append(cwds, w.V("cwd"))
		}
	}
	for i, artifact := range listAt(task, "artifacts") {
		errs = append(errs, validateArtifact(fmt.Sprintf("%s artifact[%d]", prefix, i), artifact, cwds)...)
	}
	errs = append(errs, branchesErrors(prefix, task)...)
	if stub := stubIndex.O(id); stub != nil && (truthyAt(stub, "cancelled") || !py.Equal(stub.V("uid"), task.V("uid"))) {
		errs.add("%s: id is a history stub; revive only a non-cancelled stub with the same uid", prefix)
	}
	return errs
}

// valueOr is o.get(key, other).
func valueOr(o *Obj, key string, other any) any {
	if o.Has(key) {
		return o.V(key)
	}
	return other
}

func listOrEmpty(o *Obj, key string) any { return valueOr(o, key, []any{}) }

// workerErrors also reports whether the worker's cwd is usable for the checks that compare directories.
func workerErrors(w, tasks *Obj, skip relief) (errs problems, usable bool) {
	id := w.S("id")
	prefix := "worker " + id
	task := tasks.O(w.S("task_id"))
	if task == nil || !contains(listOrEmpty(task, "worker_ids"), id) {
		errs.add("%s: task %s does not list it", prefix, w.S("task_id"))
	}
	errs = append(errs, runtimeErrors(prefix, w, id)...)
	for _, field := range []struct {
		key     string
		allowed []string
	}{{"kind", kinds}, {"delivery", deliveries}, {"intended_state", intendedStates}, {"observed_state", observedStates}} {
		if !py.InStrings(w.V(field.key), field.allowed) {
			errs.add("%s: invalid %s %s", prefix, field.key, py.ReprV(w.V(field.key)))
		}
	}
	if !optional(w, "interactive", isTrue) {
		errs.add("%s: interactive must be true when present", prefix)
	}
	if w.S("runtime") == "cloud" && (w.S("kind") != "git" || truthyAt(w, "interactive")) {
		errs.add("%s: a cloud worker must be a git worker and not interactive", prefix)
	}
	if !strings.HasPrefix(py.ExpandUser(w.S("cwd")), "/") {
		errs.add("%s: cwd must be an absolute path", prefix)
		return errs, false
	}
	delivery := w.V("delivery")
	if py.Equal(delivery, "files") != (w.S("kind") == "non-git") {
		errs.add("%s: delivery %s does not match kind %s", prefix, py.ReprV(delivery), py.ReprV(w.V("kind")))
	}
	if py.Equal(delivery, "push_pr") && task != nil {
		consent := orEmpty(task.V("push_consent"))
		quote := consent.V("text")
		// Quoting from the request is checked only when the consent changes (consentRequestErrors): the request comes
		// from the note, which the user may edit later.
		if !py.Truthy(quote) || consent.Has("message") && !contains(consent.V("message"), quote) {
			errs.add("%s%s", prefix, consentQuote)
		}
	}
	// A vanished session produces no deliverables, so giving it up requires none; nor does handing a worker to its replacement.
	exempt := task == nil || truthyAt(task, "cancel") || w.S("observed_state") == "missing" || truthyAt(w, "replaced_by") ||
		noResultIDs(task)[id]
	if w.S("intended_state") == "terminated" && !exempt && !py.In(id, skip.workers...) && !deliveryArtifactsOK(delivery, task) {
		errs.add("%s: termination requested but task lacks %s artifacts", prefix, py.Str(delivery))
	}
	return append(errs, validateLastReport(prefix, w.V("last_report"))...), true
}

func replacementErrors(w, workers *Obj) []string {
	if w.V("replaced_by") == nil {
		return nil
	}
	var errs problems
	target := w.S("replaced_by")
	prefix := "worker " + w.S("id")
	successor := workers.O(target)
	if successor == nil || target == w.S("id") || !py.Equal(successor.V("task_id"), w.V("task_id")) {
		errs.add("%s: replaced_by %s must name another worker of the same task", prefix, target)
	}
	if w.S("intended_state") != "terminated" {
		errs.add("%s: replaced_by requires intended_state terminated", prefix)
	}
	seen := map[string]bool{w.S("id"): true}
	for cur := successor; cur.V("replaced_by") != nil; cur = workers.O(cur.S("replaced_by")) {
		if seen[cur.S("id")] {
			errs.add("%s: replaced_by chain loops", prefix)
			break
		}
		seen[cur.S("id")] = true
	}
	return errs
}

func projectErrors(state, tasks *Obj) []string {
	var errs problems
	list := objects(projects(state))
	index := byID(list)
	last := valueOr(state.O("supervisor"), "last_project_number", 0)
	if dupes := duplicates(idsOf(list)); len(dupes) > 0 {
		errs.add("duplicate project ids: %s", py.ReprList(dupes))
	}
	for _, p := range list {
		if n, _ := idNumber(projectIDRE, p.V("id")); n > number(last) {
			errs.add("project %s: number exceeds supervisor.last_project_number %s", p.S("id"), py.Str(last))
		}
		if truthyAt(p, "close") && p.O("manager").S("intended_state") != "terminated" {
			errs.add("project %s: a closed project's manager must be intended terminated", p.S("id"))
		}
	}
	for _, t := range objectsAt(state, "tasks") {
		pid := t.V("project_id")
		if pid != nil {
			if p := index.O(t.S("project_id")); p == nil || truthyAt(p, "close") {
				errs.add("task %s: project_id %s must name an open project", t.S("id"), t.S("project_id"))
			}
		}
		if t.Has("proposal") && !py.Equal(t.O("proposal").V("from"), pid) {
			errs.add("task %s: proposal.from must equal project_id", t.S("id"))
		}
		if truthyAt(t, "redos") && pid == nil {
			errs.add("task %s: redos belong to a project task", t.S("id"))
		}
	}

	seenReviews := map[[2]string]string{}
	for _, w := range objectsAt(state, "workers") {
		prefix := "worker " + w.S("id")
		task := tasks.O(w.S("task_id"))
		inProject, pid := task.V("project_id") != nil, task.S("project_id")
		review := w.O("review")
		if review != nil {
			rid := review.S("id")
			if !inProject {
				errs.add("%s: review belongs to a project task worker", prefix)
			} else if p := index.O(pid); p != nil {
				key := [2]string{pid, rid}
				if other, ok := seenReviews[key]; ok {
					errs.add("%s: review id %s is also used by %s in %s", prefix, rid, other, pid)
				}
				seenReviews[key] = w.S("id")
				limit := valueOr(p, "last_review_number", 0)
				if n, _ := idNumber(reviewIDRE, rid); n > number(limit) {
					errs.add("%s: review id %s exceeds last_review_number %s of %s", prefix, rid, py.Str(limit), pid)
				}
			}
		}
		// The approval gate is a state invariant, so a candidate that records a newer report while keeping an approved
		// worker intended archived is refused until the archive is rolled back.
		report := w.O("last_report")
		if inProject && w.S("intended_state") == "terminated" && !truthyAt(w, "replaced_by") && !truthyAt(task, "cancel") {
			ok := review.S("state") == "waived" || review.S("state") == "approved" &&
				(report == nil || py.Equal(report.V("message_ref"), review.V("message_ref")))
			if !ok {
				errs.add("%s: terminated project worker needs an approved review of its latest report "+
					"(or waived / cancel / replaced_by)", prefix)
			}
		}
		awaiting := report.S("status") == "awaiting_manager"
		if awaiting && !inProject {
			errs.add("%s: awaiting_manager is reported only by project task workers", prefix)
		}
		if awaiting != (w.V("awaiting_since") != nil) {
			errs.add("%s: awaiting_since is required exactly while last_report.status is awaiting_manager", prefix)
		}
		if cwd, ok := w.V("cwd").(string); ok && w.S("kind") == "non-git" {
			for _, p := range list {
				if dir, ok := p.V("dir").(string); ok && cwdsOverlap(cwd, dir) {
					errs.add("%s: cwd overlaps the directory of project %s", prefix, p.S("id"))
				}
			}
		}
	}
	return errs
}
