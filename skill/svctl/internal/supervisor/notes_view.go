package supervisor

import (
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// noteMovedKeys are the keys of the view that live in the notes, not in state.json.
var noteMovedKeys = map[string][]string{
	"tasks":    {"title", "request", "status", "user_actions", "agent_actions", "artifacts", "subtasks", "done_when", "review_prs"},
	"projects": {"name", "context_doc_url", "overview", "user_actions"},
	"history":  {"title", "request", "artifacts"},
}

var urlRE = py.Compile(`https?://[^\s)>\]]+`)

// noteParts is what the view takes from a note.
type noteParts struct {
	props, sections *Obj
	items           []any
}

func noteView(text string) noteParts {
	props, body, _ := parseFrontmatter(text)
	sections := parseSections(body)
	items, _ := parseArtifacts(getOr(sections, artSection, ""))
	return noteParts{props, sections, items}
}

// viewUserActions is the open user actions in the domain view shape. Requests to the agent are left out: deriveStatus
// would count them.
func viewUserActions(section any) []any {
	actions := []any{}
	for _, ua := range objects(parseUserActions(section)) {
		if !uaOpen(ua) || ua.S("kind") == "req" {
			continue
		}
		item := pick(ua, []string{"id", "description", "since"})
		if py.Truthy(ua.V("rule")) {
			closeOn := "manual"
			if ua.S("detector") == "pr_closed" {
				closeOn = "pr_closed"
			}
			item.Set("follow_up", py.Obj("rule", ua.V("rule"), "url", ua.V("url"), "close_on", closeOn))
		}
		if ua.S("kind") == "auto" {
			item.Set("detector", ua.V("detector"))
		}
		if py.Truthy(ua.V("answer_required")) {
			item.Set("needs_answer", true)
		}
		actions = append(actions, item)
	}
	return actions
}

// viewAgentActions is the open numbered requests to the agent (AA-NNNN). splitView acks them when the task leaves the
// view. texts are the user's words in each: its heading, its request, and the follow-ups of its thread (a push consent may
// quote one).
func viewAgentActions(section any) []any {
	actions := []any{}
	for _, ua := range objects(parseUserActions(section)) {
		if ua.S("kind") != "req" || !py.Truthy(ua.V("id")) || !uaOpen(ua) {
			continue
		}
		texts := []any{ua.V("description"), ua.V("body")}
		for _, m := range objects(ua.L("thread")) {
			if m.S("from") == "user" {
				texts = append(texts, m.V("text"))
			}
		}
		item := pick(ua, []string{"id", "description", "since"})
		item.Set("texts", slices.DeleteFunc(texts, func(t any) bool { return !py.Truthy(t) }))
		actions = append(actions, item)
	}
	return actions
}

// requestText is the task request: the 依頼の原文 callout of `## 概要` when there is one, else the whole section.
func requestText(section any) string {
	text := textOf(section)
	lines := strings.Split(text, "\n")
	k := slices.IndexFunc(lines, func(line string) bool { return py.RStrip(line) == quoteHead })
	if k < 0 {
		return py.Strip(text)
	}
	return strings.Trim(strings.Join(unquote(lines[k+1:markEnd(lines, k)]), "\n"), "\n")
}

// reviewPRs is the labels of the open PRs of `## 成果物` rows that wait for a review, or none while another open PR is a
// draft or has changes requested: that one is the user's or the agent's to move on.
func reviewPRs(items []any) []any {
	labels := []any{}
	for _, item := range objects(items) {
		status := objectOf(item.V("status"))
		state, review := status.V("state"), status.V("review")
		if !py.Equal(item.At("kind"), "pr") || !py.In(state, "draft", "open") {
			continue
		}
		if py.Equal(state, "draft") || py.Equal(review, "changes_requested") {
			return []any{}
		}
		// Without a required review, an open PR whose CI passed is still not ready only under a `review: approved` rule (or
		// with a conflict, which a worker takes up at once).
		if py.Equal(review, "review_required") ||
			py.Equal(review, "none") && status.V("ready") == false && py.In(status.V("ci"), "success", "none") {
			labels = append(labels, strings.TrimPrefix(strOf(artText(item)), "pr "))
		}
	}
	return labels
}

func noteTitle(item, props *Obj) any {
	// The digest must not fail when the vault cannot be read: show the uid and the note path instead.
	return py.Or(props.V("title"), py.Str(item.V("uid"))+" ("+py.Str(item.V("note"))+")")
}

// highest is max(numbers + [last]).
func highest(numbers []int, last any) any {
	if len(numbers) == 0 {
		return last
	}
	return max(slices.Max(numbers), intOf(last))
}

func artifactNumbers(items []any) []int {
	var numbers []int
	for _, item := range objects(items) {
		numbers = append(numbers, intOf(item.At("n")))
	}
	return numbers
}

// joinView is the domain view of a v3 state. notes maps uid to note text (after this commit's ops).
// Tasks get title, request (## 概要), done_when (## 完了条件), open user actions, artifacts (## 成果物 rows numbered art_from
// or later) and status; stubs get title, request and the rows before the art_from of a revived task with the same id (all
// rows otherwise); projects get name, context_doc_url, overview (## 概要) and user actions.
func joinView(state, notes *Obj) *Obj {
	view := py.DeepCopy(state).(*Obj)
	view.Set("schema_version", schemaVersion)
	parsed := map[string]noteParts{}
	var numbers []int
	for _, uid := range notes.Keys() {
		text, ok := notes.V(uid).(string)
		if !ok {
			continue
		}
		note := noteView(text)
		parsed[uid] = note
		for _, ua := range objects(parseUserActions(note.sections.V(uaSection))) {
			if py.Truthy(ua.V("id")) {
				numbers = append(numbers, uaNumber(ua.V("id")))
			}
		}
		for _, st := range objects(parseSubtasks(note.sections.V(stSection))) {
			if py.Truthy(st.V("id")) {
				number, _ := idNumber(stIDRE, st.V("id"))
				numbers = append(numbers, number)
			}
		}
	}
	noteOf := func(item *Obj) noteParts {
		switch uid := item.V("uid").(type) {
		case string:
			if note, ok := parsed[uid]; ok {
				return note
			}
		case []any, *Obj:
			py.Raise("TypeError", "unhashable type: '%s'", py.TypeName(uid))
		}
		return noteParts{props: py.NewObject(), sections: py.NewObject()}
	}
	sup := py.Dict(view.At("supervisor"))
	sup.Set("last_action_number", highest(numbers, getOr(sup, "last_action_number", 0)))
	names := map[string]any{}
	for _, project := range objects(py.Items(getOr(view, "projects", []any{}))) {
		note := noteOf(project)
		var url any
		if m := urlRE.Search(textOf(note.sections.V("概要")) + "\n" + textOf(note.sections.V("関連資料"))); m != nil {
			url = m.Group(0)
		}
		project.Update(py.Obj("name", noteTitle(project, note.props), "context_doc_url", url,
			"overview", py.Strip(textOf(note.sections.V("概要"))),
			"user_actions", viewUserActions(note.sections.V(uaSection))))
		names[py.Str(project.At("id"))] = project.V("name")
	}
	workers, live := py.NewObject(), map[string]*Obj{}
	for _, w := range objects(py.Items(view.At("workers"))) {
		workers.Set(py.Str(w.At("id")), w)
	}
	tasks := objects(py.Items(view.At("tasks")))
	for _, task := range tasks {
		live[py.Str(task.At("id"))] = task
	}
	for _, task := range tasks {
		note := noteOf(task)
		foldLegacyBranches(task, artifactsView(note.items, task.V("art_from")))
		request := requestText(note.sections.V("概要"))
		title := noteTitle(task, note.props)
		task.Update(py.Obj("title", title, "request", request,
			"user_actions", viewUserActions(note.sections.V(uaSection)),
			"agent_actions", viewAgentActions(note.sections.V(uaSection)),
			"subtasks", slices.DeleteFunc(parseSubtasks(note.sections.V(stSection)), func(st any) bool { return !py.Truthy(st.(*Obj).V("id")) }),
			"done_when", py.Strip(textOf(note.sections.V(doneWhenSection))),
			"review_prs", reviewPRs(numberedFrom(note.items, intOf(py.Or(task.V("art_from"), 1)))),
			"last_artifact_number", highest(artifactNumbers(note.items), getOr(task, "last_artifact_number", 0))))
		task.Set("status", deriveStatus(task, workers))
		if stored, ok := task.V("proposal").(*Obj); ok {
			// A task picked up from a proposal note stores only {from, message_ref}; the note is the proposal.
			proposal := py.Obj("title", title, "text", request)
			proposal.Update(stored)
			task.Set("proposal", proposal)
		}
	}
	for _, stub := range objects(py.Items(view.At("history"))) {
		note := noteOf(stub)
		items := note.items
		if task := live[py.Str(stub.At("id"))]; task != nil {
			from := intOf(py.Or(task.V("art_from"), 1))
			items = slices.DeleteFunc(slices.Clone(items), func(item any) bool { return intOf(item.(*Obj).V("n")) >= from })
		}
		foldLegacyBranches(stub, artifactsView(items, nil))
		stub.Update(py.Obj("title", noteTitle(stub, note.props), "request", requestText(note.sections.V("概要")),
			"last_artifact_number", highest(artifactNumbers(note.items), getOr(stub, "last_artifact_number", 0))))
		if stub.Has("project") {
			id := py.Dict(stub.V("project")).At("id")
			name, ok := names[py.Str(id)]
			if !ok {
				name = id
			}
			stub.Set("project", py.Obj("id", id, "name", name))
		}
	}
	return view
}

func uaAddOp(ownerID any, ua *Obj) *Obj {
	followUp := objectOf(ua.V("follow_up"))
	detector := ua.V("detector")
	if detector == nil && isWaitingStart(ua, ownerID) {
		detector = "start_possible"
	}
	if detector == nil && py.Equal(followUp.V("close_on"), "pr_closed") {
		detector = "pr_closed"
	}
	item := py.Obj("id", ua.At("id"), "description", ua.At("description"), "kind", "ask")
	if py.Truthy(detector) {
		item.Set("kind", "auto")
		item.Set("detector", detector)
	}
	if py.Truthy(ua.V("needs_answer")) {
		item.Set("answer_required", true)
	}
	if followUp.Len() > 0 {
		item.Set("rule", followUp.V("rule"))
		item.Set("url", followUp.V("url"))
	}
	if py.Truthy(ua.V("since")) {
		item.Set("since", ua.V("since"))
	}
	return py.Obj("op", "ua_add", "ua", item)
}

// actionIDs is the ids of the actions at key.
func actionIDs(item *Obj, key string) map[string]bool {
	ids := map[string]bool{}
	for _, ua := range objects(py.Items(getOr(item, key, []any{}))) {
		ids[strOf(ua.At("id"))] = true
	}
	return ids
}

// splitView is the state and the ops for a view that nextState returned. ops ({uid: [op, ...]}, or nil) gain a ua_add for
// each user action nextState added and a ua_ack for each it removed (including every open action of a task it moved to
// history). last_action_number rises to the highest number used.
func splitView(cand, view, ops *Obj) (state, opsAll *Obj, err error) {
	state = py.DeepCopy(view).(*Obj)
	state.Set("schema_version", schemaVersion)
	opsAll = py.NewObject()
	if ops != nil {
		for _, uid := range ops.Keys() {
			opsAll.Set(uid, slices.Clone(py.Items(ops.V(uid))))
		}
	}
	var numbers []int
	for _, key := range []string{"tasks", "projects"} {
		after := map[string]*Obj{}
		for _, o := range objects(py.Items(getOr(view, key, []any{}))) {
			after[py.Str(o.At("id"))] = o
		}
		for _, old := range objects(py.Items(getOr(cand, key, []any{}))) {
			now := after[py.Str(old.At("id"))]
			before, open := actionIDs(old, "user_actions"), actionIDs(now, "user_actions")
			var changes []any
			for _, ua := range objects(py.Items(getOr(now, "user_actions", []any{}))) {
				numbers = append(numbers, uaNumber(ua.V("id")))
				if !before[ua.S("id")] {
					changes = append(changes, uaAddOp(old.V("id"), ua))
				}
			}
			ack := func(id any) { changes = append(changes, py.Obj("op", "ua_ack", "id", id)) }
			for _, id := range sortedKeys(before) {
				if !open[id] {
					ack(id)
				}
			}
			requests := actionIDs(now, "agent_actions")
			for _, ua := range objects(py.Items(getOr(old, "agent_actions", []any{}))) {
				if !requests[strOf(ua.At("id"))] {
					ack(ua.V("id"))
				}
			}
			if changes != nil {
				uid := py.Str(old.V("uid"))
				opsAll.Set(uid, append(opsAll.L(uid), changes...))
			}
		}
	}
	sup := py.Dict(state.At("supervisor"))
	sup.Set("last_action_number", highest(numbers, getOr(sup, "last_action_number", 0)))
	uids := map[string]any{}
	for _, t := range objects(py.Items(cand.At("tasks"))) {
		uids[py.Str(t.At("id"))] = t.V("uid")
	}
	for key, moved := range noteMovedKeys {
		for _, item := range objects(py.Items(getOr(state, key, []any{}))) {
			for _, k := range moved {
				item.Del(k)
			}
		}
	}
	for _, stub := range objects(py.Items(state.At("history"))) {
		if uid := uids[py.Str(stub.At("id"))]; !py.Truthy(stub.V("uid")) && py.Truthy(uid) {
			stub.Set("uid", uid)
		}
		if stub.Has("project") {
			stub.Set("project", py.Obj("id", py.Dict(stub.V("project")).At("id")))
		}
	}
	return state, opsAll, nil
}
