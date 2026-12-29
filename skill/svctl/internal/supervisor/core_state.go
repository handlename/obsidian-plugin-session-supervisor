package supervisor

import (
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	schemaVersion = 3
	historyKeep   = 20
)

var (
	activeObserved      = []string{"running", "idle", "needs_input", "missing"}
	legacyArtifactKinds = []string{"branch", "commit"}
	projectIDRE         = py.Compile(`^P-(\d{4,})$`)
	taskIDRE            = py.Compile(`^T-(\d{4,})$`)
	reviewIDRE          = py.Compile(`^R-(\d{4,})$`)
	uaIDRE              = py.Compile(`^(?:UA|AA)-(\d+)$`)
	httpURLRE           = py.Compile(`^https?://`, "i")
	japaneseRE          = py.Compile(`[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]`)
	reviewWaitText      = map[string]string{"ja": "PR のレビュー: ", "en": "Review of "}
)

func serialize(state any) string {
	return py.Encode(state, py.Format{Item: ", ", Key: ": ", Indent: 2, Sort: true}) + "\n"
}

func emptyState(dir string) *Obj {
	return py.Obj(
		"schema_version", schemaVersion,
		"rev", 0,
		"updated_at", nil,
		"supervisor", py.Obj(
			"dir", dir,
			"session_ids", []any{},
			"termination_consent", nil,
			"last_project_number", 0,
			"last_action_number", 0,
			"note_warnings", py.NewObject(),
			"note_journal", nil,
		),
		"tasks", []any{},
		"workers", []any{},
		"history", []any{},
		"projects", []any{},
	)
}

func isHTTPURL(v any) bool {
	s, ok := v.(string)
	return ok && httpURLRE.Match(s) != nil
}

// A vanished session cannot be terminated, so a missing worker the supervisor gave up on counts as finished.
func finished(worker *Obj) bool {
	return worker.S("intended_state") == "terminated" && py.In(worker.V("observed_state"), "terminated", "missing")
}

// A worker holds its session (and a non-git worker its cwd) from start until its termination is observed, so a
// termination request that was refused still counts.
func occupies(worker *Obj) bool {
	intended := worker.S("intended_state")
	return intended == "running" || intended == "terminated" && !finished(worker)
}

func occupiesCwd(worker *Obj) bool { return worker.S("kind") == "non-git" && occupies(worker) }

func cwdsOverlap(a, b string) bool { return locations.Under(a, b) || locations.Under(b, a) }

func projects(state *Obj) []any { return state.L("projects") }

func cwdBusy(state *Obj, cwd string) bool {
	// A project directory belongs to its manager session for the project's whole life.
	for _, item := range projects(state) {
		if p, ok := item.(*Obj); ok {
			if dir, ok := p.V("dir").(string); ok && cwdsOverlap(dir, cwd) {
				return true
			}
		}
	}
	for _, item := range listAt(state, "workers") {
		if w := py.Dict(item); occupiesCwd(w) && cwdsOverlap(text(w.At("cwd")), cwd) {
			return true
		}
	}
	return false
}

// uaIDs is every UA-/AA- action id; user and agent actions of tasks and projects share one numbering.
func uaIDs(state *Obj) []any {
	ids := []any{}
	for _, item := range slices.Concat(listAt(state, "tasks"), projects(state)) {
		owner, _ := item.(*Obj)
		for _, key := range []string{"user_actions", "agent_actions"} {
			for _, action := range owner.L(key) {
				if ua, ok := action.(*Obj); ok {
					ids = append(ids, ua.V("id"))
				}
			}
		}
	}
	return ids
}

// nextUANumber never reuses a number: the counter covers user actions already acked in the notes.
func nextUANumber(state *Obj) int {
	last := numberAt(orEmpty(state.V("supervisor")), "last_action_number")
	for _, id := range uaIDs(state) {
		if n, ok := idNumber(uaIDRE, id); ok {
			last = max(last, n)
		}
	}
	return last + 1
}

func idNumber(re *py.RE, v any) (n int, ok bool) {
	s, isString := v.(string)
	if !isString {
		return 0, false
	}
	m := re.Match(s)
	if m == nil {
		return 0, false
	}
	return digitsValue(m.Group(1)), true
}

func matches(re *py.RE, v any) bool {
	s, ok := v.(string)
	return ok && re.Match(s) != nil
}

func archivedExternally(worker *Obj) bool {
	return worker.S("observed_state") == "terminated" && worker.S("intended_state") != "terminated"
}

func waitsOnPR(ua *Obj) bool { return truthyAt(ua, "follow_up") || ua.S("detector") == "pr_closed" }

// keptIDs is set(task.get("kept", [])).
func keptIDs(task *Obj) []any {
	kept := listAt(task, "kept")
	for _, id := range kept {
		requireHashable(id)
	}
	return kept
}

func deriveStatus(task, workers *Obj) string {
	var own []*Obj
	for _, id := range listAt(task, "worker_ids") {
		if w := find(workers, id); w != nil {
			own = append(own, w)
		}
	}
	if truthyAt(task, "cancel") && !slices.ContainsFunc(own, occupies) {
		return "done"
	}
	kept := keptIDs(task)
	isKept := func(w *Obj) bool { return py.In(w.At("id"), kept...) }
	// While a worker has work it has not finished (intended running, not kept), a follow-up or PR-close wait is the
	// user's to do later, not a stop: a worker just sent a follow-up is still observed idle.
	working := slices.ContainsFunc(own, func(w *Obj) bool { return w.S("intended_state") == "running" && !isKept(w) })
	blocking := false
	for _, item := range listAt(task, "user_actions") {
		if !working || !waitsOnPR(py.Dict(item)) {
			blocking = true
		}
	}
	// A termination the supervisor did not request must be verified before the task can finish.
	if blocking || slices.ContainsFunc(own, archivedExternally) {
		return "needs_user"
	}
	// A kept worker's verified result is recorded; its session only waits for follow-ups, so it counts as finished.
	active, unstarted := false, false
	for _, w := range own {
		if !finished(w) && !isKept(w) {
			active = active || py.InStrings(w.V("observed_state"), activeObserved)
			unstarted = unstarted || w.S("observed_state") == "none"
		}
	}
	if active {
		return "running"
	}
	if unstarted {
		return "waiting"
	}
	// A numbered subtask left unchecked when the workers are done (a @user one, or one the user reopened) is the user's
	// turn: the user checks it, or hands the note back to the agent with it unchecked to have it done.
	for _, st := range listAt(task, "subtasks") {
		if !truthyAt(py.Dict(st), "done") {
			return "needs_user"
		}
	}
	// A batch confirmation task (references/queues-batches-prs.md 6.16) has no work of its own: it only waits for the
	// user's confirmation.
	if len(own) == 0 && truthyAt(task, "confirms") {
		return "done"
	}
	// Workers given up as missing deliver nothing, and a replaced worker was never verified; without one verified
	// termination the task needs a replacement or a cancel. An investigation worker that went missing after its findings
	// were recorded counts as finished.
	var found []any
	for _, f := range objectsAt(task, "findings") {
		requireHashable(f.V("worker_id"))
		found = append(found, f.V("worker_id"))
	}
	for _, w := range own {
		observed := w.S("observed_state")
		verified := observed == "terminated" || isKept(w) ||
			observed == "missing" && w.S("intended_state") == "terminated" && py.In(w.At("id"), found...)
		if verified && !truthyAt(w, "replaced_by") {
			return "done"
		}
	}
	return "needs_user"
}

// workFinished reports whether every worker of a live task has a verified result: kept, or intended terminated after it
// was recorded.
func workFinished(task, workers *Obj) bool {
	done := keptIDs(task)
	ids := listAt(task, "worker_ids")
	for _, id := range ids {
		if w := find(workers, id); !py.In(w.V("id"), done...) && w.S("intended_state") != "terminated" {
			return false
		}
	}
	return len(ids) > 0
}

// serialStatus is {task, ready, waiting_for, base} of a task of a serial queue (`after`,
// references/queues-batches-prs.md 6.15). It is ready once its nearest predecessor that is not cancelled has finished its
// work (or is in history or gone); `base` is the branch of the nearest finished predecessor with a work branch
// (taskBranches) in the repository cwd, from which its git worker starts.
func serialStatus(state *Obj, taskID string, cwd any) (*Obj, error) {
	tasks, stubs := byID(objectsAt(state, "tasks")), byID(objectsAt(state, "history"))
	workers := byID(objectsAt(state, "workers"))
	if !tasks.Has(taskID) {
		return nil, fail("no live task %s", taskID)
	}
	out := py.Obj("task", taskID, "ready", true, "waiting_for", nil, "base", nil)
	checked, seen, pred := false, []any{taskID}, tasks.O(taskID).V("after")
	for py.Truthy(pred) {
		requireHashable(pred)
		if py.In(pred, seen...) {
			break
		}
		seen = append(seen, pred)
		item := find(tasks, pred)
		live := item != nil
		if !live {
			item = find(stubs, pred)
		}
		if item == nil {
			break
		}
		if !truthyAt(item, "cancel") && !truthyAt(item, "cancelled") {
			if !checked && live && !workFinished(item, workers) {
				out.Set("ready", false)
				out.Set("waiting_for", pred)
				return out, nil
			}
			checked = true
			base, found := "", false
			for _, b := range taskBranches(item) {
				ref, _ := py.Dict(b).V("ref").(string)
				if dir, branch, ok := strings.Cut(ref, "#"); ok && py.Truthy(cwd) && locations.Real(dir) == locations.Real(text(cwd)) {
					base, found = branch, true
				}
			}
			if found {
				out.Set("base", base)
				return out, nil
			}
		}
		pred = item.V("after")
	}
	return out, nil
}

// awaitingReview reports a batch member (references/queues-batches-prs.md 6.16) whose only open user action is its
// completion ask: its work is finished and waits for the user's confirmation through the batch's review task.
func awaitingReview(task *Obj) bool {
	return truthyAt(task, "batch") && truthyAt(task, "user_actions") && onlyDetectors(listAt(task, "user_actions"), "task_done")
}

func onlyDetectors(actions []any, detectors ...string) bool {
	for _, ua := range actions {
		if !py.InStrings(py.Dict(ua).V("detector"), detectors) {
			return false
		}
	}
	return true
}

// externalWait is what a task of the view waits for from someone other than the user and the agents, or nil: the
// recorded external_wait while no worker is at work, or the review of its open PRs (review_prs) when nothing else is
// open but the completion ask or an action that ends with the PR (references/queues-batches-prs.md 6.20).
func externalWait(task, workers *Obj) any {
	if deriveStatus(task, workers) != "needs_user" {
		return nil
	}
	summary := func(v any) any {
		s, err := noteSummary(v)
		if err != nil {
			panic(err)
		}
		return s
	}
	if wait := task.V("external_wait"); py.Truthy(wait) {
		return summary(py.Dict(wait).At("for"))
	}
	labels := task.V("review_prs")
	if !py.Truthy(labels) || awaitingReview(task) || !onlyDetectors(listAt(task, "user_actions"), "task_done", "pr_closed") ||
		deriveStatus(task.Copy("user_actions", []any{}), workers) != "done" {
		return nil
	}
	return summary(reviewWaitText[noteLang(task.V("request"))] + joinList(labels))
}

func noResultIDs(task *Obj) map[string]bool {
	ids := map[string]bool{}
	for _, n := range objectsAt(task, "no_result") {
		id := n.At("worker_id")
		requireHashable(id)
		if s, ok := id.(string); ok {
			ids[s] = true
		}
	}
	return ids
}

// taskBranches is the work branches of a task or stub, oldest first: {ref: "<cwd>#<branch>", head, pushed}. Work branches
// are no artifacts; they live in task.branches. A note written before that may still hold a `branch` row directly followed
// by a `commit` row: such a pair reads as one entry ahead of task.branches (no new rows of those kinds are written).
func taskBranches(task *Obj) []any {
	out := []any{}
	var rows []any
	if truthyAt(task, "artifacts") {
		rows = py.Items(task.V("artifacts"))
	}
	for i, item := range rows {
		a, next := py.Dict(item), py.NewObject()
		if i+1 < len(rows) {
			next = py.Dict(rows[i+1])
		}
		if a.S("kind") == "branch" && next.S("kind") == "commit" {
			url, isString := next.V("url").(string)
			pushed := truthyAt(a, "url") || isString && truthyAt(next, "ref") && strings.HasSuffix(url, "/commit/"+py.Str(next.V("ref")))
			out = append(out, py.Obj("ref", a.V("ref"), "head", next.V("ref"), "pushed", pushed))
		}
	}
	return append(out, task.L("branches")...)
}

// workerBranch is the newest work branch entry of a git worker (its `<cwd>#<branch>`), or nil.
func workerBranch(task, worker *Obj) *Obj {
	ref := py.Str(worker.V("cwd")) + "#" + py.Str(worker.V("branch"))
	branches := taskBranches(task)
	for i := len(branches) - 1; i >= 0; i-- {
		if b := py.Dict(branches[i]); py.Equal(b.V("ref"), ref) {
			return b
		}
	}
	return nil
}

// foldLegacyBranches sets the view's artifacts and branches of a task or stub from its ## 成果物 rows (artifactsView): the
// branch / commit rows of an older note become branches entries ahead of the stored ones (skipped when a stored entry has
// the same ref, which is newer), so the view's artifacts hold only what a human reviews or reads.
func foldLegacyBranches(item *Obj, rows []any) {
	var stored, refs []any
	if truthyAt(item, "branches") {
		stored = py.Items(item.V("branches"))
	}
	for _, b := range stored {
		if b, ok := b.(*Obj); ok {
			requireHashable(b.V("ref"))
			refs = append(refs, b.V("ref"))
		}
	}
	branches := []any{}
	for _, b := range taskBranches(py.Obj("artifacts", rows)) {
		if !py.In(b.(*Obj).V("ref"), refs...) {
			branches = append(branches, b)
		}
	}
	artifacts := []any{}
	for _, a := range rows {
		if !py.InStrings(py.Dict(a).V("kind"), legacyArtifactKinds) {
			artifacts = append(artifacts, a)
		}
	}
	item.Set("artifacts", artifacts)
	if len(branches) > 0 || item.Has("branches") {
		item.Set("branches", append(branches, stored...))
	}
}

// deliveryArtifactsOK reports whether the task holds what a finished worker of this delivery leaves: a file or doc
// artifact for `files`, a work branch for `commit`, and for `push_pr` also a pr artifact or a branch observed pushed.
func deliveryArtifactsOK(delivery any, task *Obj) bool {
	var kinds []any
	if truthyAt(task, "artifacts") {
		for _, a := range objects(py.Items(task.V("artifacts"))) {
			kinds = append(kinds, a.V("kind"))
		}
	}
	if py.Equal(delivery, "files") {
		return py.In("file", kinds...) || py.In("doc", kinds...)
	}
	branches := taskBranches(task)
	if len(branches) == 0 || !py.Equal(delivery, "push_pr") {
		return len(branches) > 0
	}
	if py.In("pr", kinds...) {
		return true
	}
	for _, b := range branches {
		if truthyAt(py.Dict(b), "pushed") {
			return true
		}
	}
	return false
}

// managerHandle is the hc terminal name of the project's manager: p-0006 for P-0006 (lowercase).
func managerHandle(project *Obj) string { return strings.ToLower(py.Str(project.V("id"))) }

// noteLang is ja when the text has Japanese characters, otherwise en: the language of the user actions of a note (section 5).
func noteLang(v any) string {
	if !py.Truthy(v) {
		return "en"
	}
	s, ok := v.(string)
	if !ok {
		py.Raise("TypeError", "expected string or bytes-like object, got '%s'", py.TypeName(v))
	}
	if japaneseRE.Test(s) {
		return "ja"
	}
	return "en"
}

func isStr(v any) bool { s, ok := v.(string); return ok && s != "" }

func nonnegInt(v any) bool {
	n, ok := py.ToInt(v)
	return ok && n >= 0
}

func fieldsOK(v any, keys ...string) bool {
	o, ok := v.(*Obj)
	return ok && !slices.ContainsFunc(keys, func(key string) bool { return !isStr(o.V(key)) })
}
