package supervisor

import (
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	projectReportRE = py.Compile("```project-report[ \t]*\r?\n(.*?)\r?\n[ \t]*```", "s")
	wikilinkHeadRE  = py.Compile(`\[\[([^\]|#]+)`)
	noteUIDRE       = py.Compile(`\d{8}_\d{6}`)
)

// projectOf is _project.
func projectOf(state *Obj, id any) (*Obj, error) {
	if project := firstWith(objects(projects(state)), "id", id); project != nil {
		return project, nil
	}
	return nil, fail("project %s not found", py.Str(id))
}

// parseProjectReport extracts the last project-report block of a project manager's message. expect is the project id, or
// nil to accept any.
func parseProjectReport(text string, expect any) *Obj {
	refuse := func(message string) *Obj { return py.Obj("ok", false, "error", message) }
	blocks := projectReportRE.FindAll(text)
	if len(blocks) == 0 {
		return refuse("no project-report block found")
	}
	value, err := py.Decode(blocks[len(blocks)-1].Group(1))
	if err != nil {
		return refuse("invalid JSON in project-report block: " + err.Error())
	}
	report, ok := value.(*Obj)
	if !ok {
		return refuse("project-report must be a JSON object")
	}
	var missing []string
	for _, f := range []string{"project_id", "status", "summary", "reviews", "plans", "questions"} {
		if !report.Has(f) {
			missing = append(missing, f)
		}
	}
	if missing != nil {
		return refuse("missing fields: " + py.ReprList(missing))
	}
	if !py.InStrings(report.V("status"), managerReportStatuses) {
		return refuse("invalid status " + py.ReprV(report.V("status")))
	}
	if !areStrings(report.V("project_id"), report.V("summary")) {
		return refuse("project_id and summary must be strings")
	}
	questions, ok := report.V("questions").([]any)
	if !ok || slices.ContainsFunc(questions, func(q any) bool { return !validQuestion(q) }) {
		return refuse("questions must be a list of non-empty strings or {task_id: T-NNNN, text} objects")
	}
	if report.S("status") == "needs_input" && len(questions) == 0 {
		return refuse("status needs_input requires at least one question")
	}
	reviews, ok1 := report.V("reviews").([]any)
	plans, ok2 := report.V("plans").([]any)
	if !ok1 || !ok2 {
		return refuse("reviews and plans must be lists")
	}
	for _, item := range reviews {
		if problem := reviewProblem(item); problem != "" {
			return refuse(problem)
		}
	}
	for _, item := range plans {
		if problem := planProblem(item); problem != "" {
			return refuse(problem)
		}
	}
	if report.Has("knowledge") {
		knowledge, ok := report.V("knowledge").([]any)
		if !ok {
			return refuse("knowledge, when given, must be a list")
		}
		for _, item := range knowledge {
			if problem := knowledgeErrors(item); py.Truthy(problem) {
				return py.Obj("ok", false, "error", problem)
			}
		}
	}
	if report.Has("done") && py.Strip(report.S("done")) == "" {
		return refuse("done, when given, must be a non-empty summary string")
	}
	if expect != nil && !py.Equal(report.V("project_id"), expect) {
		return refuse("project_id " + py.ReprV(report.V("project_id")) + " does not match " + py.ReprV(expect))
	}
	return py.Obj("ok", true, "report", report)
}

func areStrings(values ...any) bool {
	return !slices.ContainsFunc(values, func(v any) bool { _, ok := v.(string); return !ok })
}

// stringOrMissing is isinstance(o.get(key, ""), str).
func stringOrMissing(o *Obj, key string) bool { return !o.Has(key) || areStrings(o.V(key)) }

func validQuestion(q any) bool {
	if s, ok := q.(string); ok && s != "" {
		return true
	}
	return fieldsOK(q, "task_id", "text") && taskIDRE.Match(q.(*Obj).S("task_id")) != nil
}

func reviewProblem(item any) string {
	r, ok := item.(*Obj)
	if ok {
		_, ok = idNumber(reviewIDRE, r.V("review_id"))
	}
	if !ok {
		return "each review needs review_id R-NNNN"
	}
	head := "review " + r.S("review_id") + ": "
	switch {
	case !py.InStrings(r.V("verdict"), []string{"approve", "reject"}):
		return head + "verdict must be approve or reject"
	case !stringOrMissing(r, "comment") || !stringOrMissing(r, "redo"):
		return head + "comment and redo must be strings"
	case r.S("verdict") == "reject" && py.Strip(r.S("redo")) == "":
		return head + "reject requires a non-empty redo"
	}
	return ""
}

func planProblem(item any) string {
	plan, _ := item.(*Obj)
	switch plan.V("kind").(type) {
	case []any, *Obj:
		name := py.TypeName(plan.V("kind"))
		py.Raise("TypeError", "cannot use '%s' as a dict key (unhashable type: '%s')", name, name)
	}
	kind, keys := plan.S("kind"), []string(nil)
	switch kind {
	case "redo":
		keys = []string{"task_id", "text"}
	case "new":
		keys = []string{"title", "text"}
	default:
		return "each plan needs kind redo or new"
	}
	if !fieldsOK(plan, keys...) || !stringOrMissing(plan, "worker_id") {
		return "a " + kind + " plan needs non-empty " + strings.Join(keys, " and ") + " (worker_id, when given, a string)"
	}
	if !stringOrMissing(plan, "done_when") {
		return "a " + kind + " plan's done_when, when given, must be a string"
	}
	return ""
}

// liveWorker reports whether a worker can take a message right now.
func liveWorker(worker *Obj) bool {
	return worker.S("intended_state") == "running" && py.InStrings(worker.V("observed_state"), []string{"running", "idle", "needs_input"})
}

func reviewAction(worker *Obj, verdict string, running []any) string {
	review := py.Dict(worker.At("review"))
	if review.S("state") == "requested" && !py.Truthy(worker.V("replaced_by")) {
		matches := py.Equal(orEmpty(worker.V("last_report")).V("message_ref"), review.V("message_ref")) || gone(worker)
		if matches && !py.In(worker.At("id"), running...) {
			return verdict + "_ok"
		}
		if !py.Equal(review.V("stale_notified"), review.V("message_ref")) {
			return "stale_notify"
		}
	}
	return "stale_silent"
}

// planActions turns a project-report's reviews and plans into the operations the supervisor performs. It does not modify
// state. running holds the worker ids the supervisor just found running with get. For a project with a note (uid), a new
// task proposal becomes proposal_note (a backlog/user task note with parent); titles are the titles of its backlog/user
// child notes, which make a proposal with the same title a duplicate.
func planActions(state *Obj, projectID any, report *Obj, running, titles []any) ([]any, error) {
	project, err := projectOf(state, projectID)
	if err != nil {
		return nil, err
	}
	tasks, workers := byID(objectsAt(state, "tasks")), objectsAt(state, "workers")
	workersByID, byReview := byID(workers), py.NewObject()
	for _, w := range workers {
		if review, ok := w.V("review").(*Obj); ok && py.Equal(find(tasks, w.V("task_id")).V("project_id"), projectID) {
			byReview.Set(py.Str(review.At("id")), w)
		}
	}
	actions := []any{}
	for _, r := range objectsAt(report, "reviews") {
		base := py.Obj("review_id", r.At("review_id"), "verdict", r.At("verdict"), "comment", r.S("comment"), "redo", r.S("redo"))
		w := find(byReview, r.V("review_id"))
		switch {
		case w == nil:
			actions = append(actions, base.Copy("kind", "stale_silent", "reason", "no such review in this project"))
		case py.Truthy(find(tasks, w.V("task_id")).V("cancel")):
			actions = append(actions, base.Copy("kind", "stale_silent", "reason", "the task was cancelled"))
		default:
			actions = append(actions, base.Copy("kind", reviewAction(w, r.S("verdict"), running), "worker_id", w.At("id"), "task_id", w.At("task_id")))
		}
	}
	plans := &planner{state: state, project: project, tasks: tasks, workers: workersByID, titles: slices.Clone(titles)}
	plans.stubs = byID(objectsAt(state, "history"))
	for _, ua := range objectsAt(project, "user_actions") {
		if proposal, ok := ua.V("proposal").(*Obj); ok {
			plans.titles = append(plans.titles, proposal.At("title"))
		}
	}
	for _, plan := range objectsAt(report, "plans") {
		if plan.At("kind") == "new" {
			actions = append(actions, plans.proposal(plan))
		} else {
			actions = append(actions, plans.redo(plan))
		}
	}
	if py.Truthy(project.V("uid")) {
		for _, k := range objectsAt(report, "knowledge") {
			actions = append(actions, py.Obj("kind", "knowledge", "uid", project.V("uid"), "key", k.At("key"), "text", py.Strip(py.Str(k.At("text")))))
		}
	}
	if report.S("status") == "needs_input" {
		for _, item := range listAt(report, "questions") {
			actions = append(actions, questionAction(item, tasks, project, projectID))
		}
	}
	if py.Truthy(report.V("done")) {
		actions = append(actions, py.Obj("kind", "project_done", "summary", report.V("done")))
	}
	return actions, nil
}

// planner holds what the plans of one report share: a title or a redo that an earlier plan used is a duplicate.
type planner struct {
	state, project, tasks, workers, stubs *Obj
	titles, redos                         []any
}

func (p *planner) proposal(plan *Obj) *Obj {
	title := plan.At("title")
	dup := py.In(title, p.titles...)
	p.titles = append(p.titles, title)
	if dup {
		return py.Obj("kind", "proposal_dup", "title", title, "text", plan.At("text"))
	}
	action := py.Obj("kind", "proposal_add", "title", title, "text", plan.At("text"))
	if py.Truthy(p.project.V("uid")) {
		action.Set("kind", "proposal_note")
		action.Set("parent", p.project.V("uid"))
		if doneWhen := py.Strip(plan.S("done_when")); doneWhen != "" {
			action.Set("done_when", doneWhen)
		}
	}
	return action
}

func (p *planner) redo(plan *Obj) *Obj {
	id, text, projectID := plan.At("task_id"), plan.At("text"), p.project.V("id")
	action := py.Obj("task_id", id, "text", text)
	task := find(p.tasks, id)
	if task == nil {
		if py.Equal(orEmpty(find(p.stubs, id).V("project")).V("id"), projectID) {
			return action.Copy("kind", "redo_archived")
		}
		return action.Copy("kind", "redo_foreign")
	}
	if !py.Equal(task.V("project_id"), projectID) {
		return action.Copy("kind", "redo_foreign")
	}
	if py.In([]any{id, text}, p.redos...) || firstWith(objectsAt(task, "redos"), "text", text) != nil {
		return action.Copy("kind", "redo_dup")
	}
	p.redos = append(p.redos, []any{id, text})
	var running []*Obj
	for _, wid := range listAt(task, "worker_ids") {
		if w := find(p.workers, wid); w != nil && liveWorker(w) {
			running = append(running, w)
		}
	}
	target := firstWith(running, "id", plan.V("worker_id"))
	if target == nil && len(running) == 1 {
		target = running[0]
	}
	if target != nil {
		return action.Copy("kind", "redo_send", "worker_id", target.At("id"))
	}
	ids, kind := []any{}, "redo_start"
	for _, w := range running {
		ids, kind = append(ids, w.At("id")), "redo_ambiguous"
	}
	return action.Copy("kind", kind, "worker_ids", ids)
}

// questionAction puts a question about one task of this project on that task's note; anything else stays on the project
// note.
func questionAction(item any, tasks, project *Obj, projectID any) *Obj {
	q, ok := item.(*Obj)
	if !ok {
		return py.Obj("kind", "question", "uid", project.V("uid"), "text", item)
	}
	if task := find(tasks, q.At("task_id")); task != nil && py.Equal(task.V("project_id"), projectID) {
		return py.Obj("kind", "question", "task_id", task.At("id"), "uid", task.V("uid"), "text", q.At("text"))
	}
	return py.Obj("kind", "question", "uid", project.V("uid"), "text", py.Str(q.At("task_id"))+": "+py.Str(q.At("text")))
}

// linksNote reports whether a parent property links the note uid: "[[uid]]", a path ending in uid.md, or a list of those.
func linksNote(parent any, uid string) bool {
	return slices.ContainsFunc(noteUIDRE.FindAll(py.Encode(parent, py.Default)), func(m *py.M) bool { return m.Group(0) == uid })
}

func lastSegment(path string) string { return path[strings.LastIndexByte(path, '/')+1:] }

// parentProjectID is the id of the open project whose note the parent property links ([[uid]], [[path|alias]], a path, or
// a list of those), or nil. The plugin's project command writes [[<path without .md>|<title>]].
func parentProjectID(state *Obj, parent any) any {
	values, ok := parent.([]any)
	if !ok {
		values = []any{parent}
	}
	names := map[string]bool{}
	for _, value := range values {
		text, ok := value.(string)
		if !ok {
			continue
		}
		targets := []string{text}
		if found := wikilinkHeadRE.FindAll(text); len(found) > 0 {
			targets = nil
			for _, m := range found {
				targets = append(targets, m.Group(1))
			}
		}
		for _, target := range targets {
			names[strings.TrimSuffix(lastSegment(py.Strip(target)), ".md")] = true
		}
	}
	delete(names, "")
	for _, p := range objectsAt(state, "projects") {
		note := strings.TrimSuffix(lastSegment(p.S("note")), ".md")
		if !py.Truthy(p.V("close")) && (names[p.S("uid")] || names[note]) {
			return p.At("id")
		}
	}
	return nil
}

// proposalTitles are the titles of the backlog/user task notes whose parent is the project note: proposals waiting for
// the user. texts is {path: text}.
func proposalTitles(texts *Obj, projectUID string) []any {
	titles := map[string]bool{}
	for _, path := range texts.Keys() {
		props, _, _ := parseFrontmatter(texts.S(path))
		title, ok := props.V("title").(string)
		if noteKind(props) == "task" && props.S("status") == "backlog" && props.S("assignee") == "user" && ok && linksNote(props.V("parent"), projectUID) {
			titles[title] = true
		}
	}
	return py.List(sortedKeys(titles))
}

func tableRow(values ...any) string {
	cells := make([]string, len(values))
	for i, v := range values {
		text := "-"
		if v != nil && v != "" {
			text = py.Str(v)
		}
		cells[i] = strings.ReplaceAll(strings.ReplaceAll(text, "|", `\|`), "\n", " ")
	}
	return "| " + strings.Join(cells, " | ") + " |"
}

// roster is the Markdown roster of a project's workers and open reviews, sent to its manager session. `terminal` is the
// hc name of a herdr worker (prefix + handle).
func roster(state *Obj, projectID any, prefix string) (string, error) {
	project, err := projectOf(state, projectID)
	if err != nil {
		return "", err
	}
	tasks := py.NewObject()
	for _, t := range objectsAt(state, "tasks") {
		if py.Equal(t.V("project_id"), projectID) {
			tasks.Set(py.Str(t.At("id")), t)
		}
	}
	var workers, open []*Obj
	for _, w := range objectsAt(state, "workers") {
		task := find(tasks, w.V("task_id"))
		if task == nil {
			continue
		}
		workers = append(workers, w)
		if orEmpty(w.V("review")).S("state") == "requested" && !py.Truthy(w.V("replaced_by")) && !py.Truthy(task.V("cancel")) {
			open = append(open, w)
		}
	}
	lines := []string{"### Workers of " + py.Str(projectID) + " " + py.Str(project.At("name")), ""}
	if workers == nil {
		lines = append(lines, "(no workers)")
	} else {
		lines = append(lines, "| worker | task | task title | worker title | cwd | session_id | observed | report | review | terminal |",
			"| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
		for _, w := range workers {
			review, terminal := "", ""
			if r := orEmpty(w.V("review")); r.Len() > 0 {
				review = py.Str(r.At("id")) + " " + py.Str(r.At("state"))
			}
			if py.Truthy(w.V("handle")) && w.S("runtime") != "cloud" {
				terminal = prefix + py.Str(w.V("handle"))
			}
			lines = append(lines, tableRow(w.At("id"), w.At("task_id"), find(tasks, w.V("task_id")).V("title"), w.V("title"), w.V("cwd"),
				w.V("session_id"), w.V("observed_state"), orEmpty(w.V("last_report")).V("status"), review, terminal))
		}
	}
	lines = append(lines, "", "### Open reviews", "")
	if open == nil {
		lines = append(lines, "(none)")
	} else {
		lines = append(lines, "| review | worker | task | ref | requested at |", "| --- | --- | --- | --- | --- |")
		for _, w := range open {
			r := w.O("review")
			lines = append(lines, tableRow(r.At("id"), w.At("id"), w.At("task_id"), r.V("ref"), r.V("at")))
		}
	}
	return strings.Join(lines, "\n") + "\n", nil
}

// runningWorkers are the ids of the herdr workers that count against max_workers.
func runningWorkers(state *Obj) []any {
	var kept []any
	for _, t := range objectsAt(state, "tasks") {
		kept = append(kept, listAt(t, "kept")...)
	}
	var out []any
	for _, w := range objectsAt(state, "workers") {
		if w.S("runtime") == "herdr" && w.S("intended_state") == "running" && !gone(w) && !py.In(w.V("id"), kept...) {
			out = append(out, w.At("id"))
		}
	}
	return out
}

// queuedStarts are the queued workers and managers to start or to leave waiting, without those of a held or cancelled item.
func queuedStarts(view *Obj) []any {
	tasks, out := byID(objectsAt(view, "tasks")), []any{}
	for _, p := range objects(projects(view)) {
		if orEmpty(p.V("manager")).S("intended_state") == "queued" && !held(p) {
			out = append(out, py.Obj("project", p.At("id")))
		}
	}
	for _, w := range objectsAt(view, "workers") {
		task := find(tasks, w.V("task_id"))
		if w.S("intended_state") != "queued" || w.S("observed_state") != "none" || task == nil || held(task) {
			continue
		}
		row := py.Obj("id", w.At("id"), "task_id", task.At("id"))
		if py.Truthy(task.V("after")) {
			serial, err := serialStatus(view, task.S("id"), w.V("cwd"))
			raiseState(err)
			row.Set("serial", serial)
		}
		if w.S("kind") == "non-git" && w.S("cwd") != "" && cwdBusy(view, locations.Real(w.S("cwd"))) {
			row.Set("cwd_busy", true)
		}
		out = append(out, row)
	}
	return out
}
