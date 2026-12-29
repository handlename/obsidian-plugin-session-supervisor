package supervisor

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// itemsAt is o.get(key, []), to go over.
func itemsAt(o *Obj, key string) []any {
	if !o.Has(key) {
		return nil
	}
	return py.Items(o.V(key))
}

// dictOrEmpty is `v or {}` where Python calls a method of dict on it.
func dictOrEmpty(v any) *Obj {
	if !py.Truthy(v) {
		return py.NewObject()
	}
	return py.Dict(v)
}

// objOrNil keeps a nil object from becoming a value that is not nil.
func objOrNil(o *Obj) any {
	if o == nil {
		return nil
	}
	return o
}

// intAt is o.get(key, missing) in arithmetic.
func intAt(o *Obj, key string, missing int) int {
	if !o.Has(key) {
		return missing
	}
	return toInt(o.V(key))
}

// toInt is the value of an int. It cuts a float, which Python also counts with until storageErrors refuses it.
func toInt(v any) int {
	switch v := v.(type) {
	case bool:
		if v {
			return 1
		}
		return 0
	case float64:
		return int(v)
	}
	n, ok := py.ToInt(v)
	if !ok {
		py.Raise("TypeError", "an int is needed, not '%s'", py.TypeName(v))
	}
	return n
}

// keyIn is `key in v`.
func keyIn(key string, v any) bool {
	switch v := v.(type) {
	case *Obj:
		return v.Has(key)
	case string:
		return strings.Contains(v, key)
	case []any:
		return py.In(key, v...)
	}
	py.Raise("TypeError", "argument of type '%s' is not iterable", py.TypeName(v))
	return false
}

func runtimeShapeErrors(prefix string, item *Obj) []string {
	var errs []string
	add := func(format string, a ...any) { errs = append(errs, prefix+": "+fmt.Sprintf(format, a...)) }
	if v := item.V("note_seen"); v != nil {
		seen, ok := v.(*Obj)
		if ok {
			for _, k := range seen.Keys() {
				_, text := seen.V(k).(string)
				ok = ok && slices.Contains(seenKeys, k) && (text || seen.V(k) == nil)
			}
		}
		if !ok {
			add("note_seen must be {%s} with strings or null", strings.Join(seenKeys, ", "))
		}
	}
	if v := item.V("user_hold"); v != nil {
		hold, ok := v.(*Obj)
		if !ok || !isStr(hold.V("at")) || !py.InStrings(hold.V("reason"), holdReasons) {
			add("user_hold must be {at, status, assignee, reason} with reason in %s", py.ReprList(holdReasons))
		}
	}
	for _, f := range [][]string{{"confirmed", "at"}, {"external_wait", "at", "for"}, {"artifacts_quarantine", "at", "ua"},
		{"done_proposed", "at", "summary"}} {
		if v := item.V(f[0]); v != nil && !fieldsOK(v, f[1:]...) {
			add("%s must be {%s} with non-empty strings", f[0], strings.Join(f[1:], ", "))
		}
	}
	if v := item.V("art_from"); item.Has("art_from") && (!nonnegInt(v) || py.Equal(v, 0)) {
		add("art_from must be a positive integer")
	}
	if item.Has("last_artifact_number") && !nonnegInt(item.V("last_artifact_number")) {
		add("last_artifact_number must be a non-negative integer")
	}
	return errs
}

// removedFormErrors are the forms of a v3 state that version 0.3.0 still read. A candidate that has one is refused, so
// that nothing it says is dropped silently; each error says what to write instead.
func removedFormErrors(state *Obj) []string {
	const gone = "was removed after version 0.3.0"
	var errs []string
	items := func(key string) []*Obj {
		var out []*Obj
		if v := state.V(key); py.Truthy(v) {
			for _, item := range py.Items(v) {
				if o, ok := item.(*Obj); ok {
					out = append(out, o)
				}
			}
		}
		return out
	}
	for _, t := range items("tasks") {
		if t.Has("awaiting_read") {
			errs = append(errs, fmt.Sprintf("task %s: awaiting_read %s; remove the key, and put a listed worker whose result "+
				"is recorded in kept", py.Str(t.V("id")), gone))
		}
	}
	check := func(prefix string, v any) {
		session := dictOrEmpty(v)
		if session.S("intended_state") == "running" && session.V("runtime") == nil {
			errs = append(errs, fmt.Sprintf("%s: a running session without runtime (started in the desktop app) %s; ask the user to "+
				"finish it in the app, then set intended_state and observed_state to terminated", prefix, gone))
		}
		if report := session.V("last_report"); py.Truthy(report) && keyIn("read_confirmed", report) {
			errs = append(errs, fmt.Sprintf("%s: last_report.read_confirmed %s; remove the key", prefix, gone))
		}
	}
	for _, w := range items("workers") {
		check("worker "+py.Str(w.V("id")), w)
	}
	for _, p := range items("projects") {
		check("project "+py.Str(p.V("id"))+": manager", p.V("manager"))
	}
	return errs
}

// storageErrors checks the v3 storage form that the domain view cannot see. notes maps uid to note text.
func storageErrors(state, notes *Obj) []string {
	if !py.Equal(state.V("schema_version"), schemaVersion) {
		return []string{fmt.Sprintf("schema_version must be %d", schemaVersion)}
	}
	var errs []string
	sup := dictOrEmpty(state.V("supervisor"))
	if sup.Has("last_action_number") && !nonnegInt(sup.V("last_action_number")) {
		errs = append(errs, "supervisor.last_action_number must be a non-negative integer")
	}
	if _, ok := sup.V("note_warnings").(*Obj); sup.Has("note_warnings") && !ok {
		errs = append(errs, "supervisor.note_warnings must be an object")
	}
	if v := sup.V("note_journal"); v != nil {
		journal, _ := v.(*Obj)
		if _, list := journal.V("entries").([]any); !list || !nonnegInt(journal.V("rev")) {
			errs = append(errs, "supervisor.note_journal must be null or {rev, entries}")
		}
	}
	liveUIDs := map[string]string{}
	for _, key := range []string{"tasks", "projects", "history"} {
		for _, item := range objects(itemsAt(state, key)) {
			prefix := key + " " + py.Str(item.V("id"))
			if item.Has("followups") {
				errs = append(errs, fmt.Sprintf("%s: followups was removed in schema_version %d; use agent_actions (AA-NNNN)", prefix, schemaVersion))
			}
			var moved []string
			for _, k := range noteMovedKeys[key] {
				if item.Has(k) {
					moved = append(moved, k)
				}
			}
			if moved != nil {
				errs = append(errs, fmt.Sprintf("%s: %s belong to the note", prefix, py.ReprList(moved)))
			}
			uid := item.S("uid")
			if uid == "" {
				errs = append(errs, prefix+": uid must be a non-empty string")
				continue
			}
			// A stub's note may be gone (the user deleted it); only live items need theirs.
			if key != "history" {
				if !notes.Has(uid) {
					errs = append(errs, fmt.Sprintf("%s: note %s not found", prefix, uid))
				}
				if other, used := liveUIDs[uid]; used {
					errs = append(errs, fmt.Sprintf("%s: uid %s is also used by %s", prefix, uid, other))
				}
				liveUIDs[uid] = prefix
			}
			errs = append(errs, runtimeShapeErrors(prefix, item)...)
		}
	}
	var stubIDs []any
	for _, s := range objects(itemsAt(state, "history")) {
		stubIDs = append(stubIDs, s.V("id"))
	}
	for _, t := range objects(itemsAt(state, "tasks")) {
		if py.In(t.V("id"), stubIDs...) && !t.Has("art_from") {
			errs = append(errs, fmt.Sprintf("tasks %s: a revived task needs art_from", py.Str(t.V("id"))))
		}
	}
	return errs
}

// noteProps is the (status, assignee) commit derives for a live task or project of the view (3.4 (1)); ok is false to
// leave the note's props alone (stubs, user_hold). An archived result has no assignee (""): keep the note's.
func noteProps(kind string, item, workers *Obj) (pair [2]string, ok bool) {
	if kind != "task" && kind != "project" {
		return pair, false
	}
	has := func(key string) bool { return py.Truthy(item.V(key)) }
	end := "cancel"
	if kind == "project" {
		end = "close"
	}
	switch {
	case has("confirmed"):
		return [2]string{"done", "user"}, true
	case has(end):
		return [2]string{"archived", ""}, true
	case has("user_hold"):
		return pair, false
	case kind == "project":
		if has("user_actions") || has("done_proposed") {
			return [2]string{"in progress", "user"}, true
		}
		return [2]string{"in progress", "agent"}, true
	}
	// Completion is the user's to confirm: a finished task is done/user only once confirmed, and a task waiting only
	// for the user to read held results is in progress/user until the user sets done/user. A batch member waiting
	// only for its confirmation is done/agent: the user confirms it with the batch's review task (references/queues-batches-prs.md 6.16).
	status := deriveStatus(item, workers)
	switch {
	case status == "done":
		return [2]string{"done", "user"}, true
	case py.Truthy(externalWait(item, workers)):
		return externalPair, true
	case awaitingReview(item):
		return [2]string{"done", "agent"}, true
	case status == "needs_user":
		return [2]string{"in progress", "user"}, true
	}
	return [2]string{"in progress", "agent"}, true
}

// idProps is {uid: {task_id, project_id}}, which commit writes to the notes of a state or view, so the kanban shows
// them. A live task wins over its stub; a project note has no task_id.
func idProps(state *Obj) *Obj {
	out := py.NewObject()
	set := func(item *Obj, taskID, projectID any) {
		if uid, ok := item.V("uid").(string); ok {
			out.Set(uid, py.Obj("task_id", taskID, "project_id", projectID))
		}
	}
	for _, sb := range objects(itemsAt(state, "history")) {
		set(sb, sb.At("id"), dictOrEmpty(sb.V("project")).V("id"))
	}
	for _, t := range objects(itemsAt(state, "tasks")) {
		set(t, t.At("id"), t.V("project_id"))
	}
	for _, p := range objects(itemsAt(state, "projects")) {
		set(p, nil, p.At("id"))
	}
	return out
}

func idChanges(text string, ids *Obj) *Obj {
	props, _, _ := parseFrontmatter(text)
	out := py.NewObject()
	for _, k := range ids.Keys() {
		if !py.Equal(props.V(k), ids.V(k)) {
			out.Set(k, ids.V(k))
		}
	}
	return out
}

// artifactNeeds is the unmet needs of a live task on its `## 成果物` rows (3.9), as text for the quarantine user action.
// items are parse_artifacts rows, not the view, so a group broken by the user is seen as broken.
func artifactNeeds(task *Obj, workers, items []any) []string {
	var rows []*Obj
	var rowValues []any
	for _, i := range objects(items) {
		if from := task.V("art_from"); from == nil || toInt(i.At("n")) >= toInt(from) {
			rows, rowValues = append(rows, i), append(rowValues, i)
		}
	}
	artifacts := artifactsView(rowValues, nil)
	recorded := py.Obj("artifacts", artifacts, "branches", task.V("branches"))
	var mine []*Obj
	for _, w := range objects(workers) {
		if py.Equal(w.V("task_id"), task.At("id")) {
			mine = append(mine, w)
		}
	}
	needs := []string{}
	for _, w := range mine {
		if w.S("intended_state") == "terminated" && !py.Truthy(task.V("cancel")) && w.S("observed_state") != "missing" &&
			!py.Truthy(w.V("replaced_by")) && !noResultIDs(task)[py.Str(w.At("id"))] && !deliveryArtifactsOK(w.V("delivery"), recorded) {
			needs = append(needs, fmt.Sprintf("%s の完了の記録(%s の成果物)", py.Str(w.At("id")), py.Str(w.V("delivery"))))
		}
	}
	urls := prURLs(recorded)
	for _, ua := range objects(itemsAt(task, "user_actions")) {
		if url := dictOrEmpty(ua.V("follow_up")).V("url"); py.Truthy(url) && !py.InStrings(url, urls) {
			needs = append(needs, fmt.Sprintf("%s の PR %s", py.Str(ua.At("id")), py.Str(url)))
		}
		for _, w := range mine {
			if w.S("kind") == "git" && isPushDecision(ua, w) && workerBranch(recorded, w) == nil {
				needs = append(needs, fmt.Sprintf("%s の対象 %s の branch %s の記録", py.Str(ua.At("id")), py.Str(w.At("id")), py.Str(w.V("branch"))))
			}
		}
	}
	kinds := map[int][]string{}
	var groups []int
	for _, i := range rows {
		g := toInt(i.At("g"))
		if _, seen := kinds[g]; !seen {
			groups = append(groups, g)
		}
		kinds[g] = append(kinds[g], py.Str(i.At("kind")))
	}
	slices.Sort(groups)
	for _, g := range groups {
		if groupIncomplete(kinds[g]) {
			needs = append(needs, fmt.Sprintf("グループ %d の branch の直後の commit", g))
		}
	}
	return needs
}

// encodable raises what Python raises when text with a lone surrogate, which JSON can hold, is written as UTF-8.
func encodable(text string) {
	if utf8.ValidString(text) {
		return
	}
	at := strings.IndexFunc(text, func(r rune) bool { return r == utf8.RuneError })
	for strings.HasPrefix(text[at:], "\uFFFD") {
		at += 3 + strings.IndexFunc(text[at+3:], func(r rune) bool { return r == utf8.RuneError })
	}
	start, count := utf8.RuneCountInString(text[:at]), 0
	first := text[at:]
	for rest := first; len(rest) >= 3 && rest[0] == 0xED && rest[1] >= 0xA0; rest = rest[3:] {
		count++
	}
	where := fmt.Sprintf("characters in position %d-%d", start, start+count-1)
	if count == 1 {
		where = fmt.Sprintf(`character '\u%04x' in position %d`, 0xD000|int(first[1]&0x3F)<<6|int(first[2]&0x3F), start)
	}
	py.Raise("UnicodeEncodeError", "'utf-8' codec can't encode %s: surrogates not allowed", where)
}

func textSHA(text string) string {
	encodable(text)
	sum := sha256.Sum256([]byte(text))
	return hex.EncodeToString(sum[:])
}

// noteValues is {status, assignee, ua_sha, art_sha, doc_shas} of a note (what note_seen tracks), or nil when its
// frontmatter is unreadable. doc_shas (project notes only, else nil) is a JSON object {section: sha} of the sections the
// user writes.
func noteValues(text string) *Obj {
	props, body, problems := parseFrontmatter(text)
	if len(problems) > 0 {
		return nil
	}
	sections := parseSections(body)
	var doc any
	if noteKind(props) == "project" {
		shas := py.NewObject()
		for _, k := range sections.Keys() {
			if !slices.Contains(docSkipSections, k) {
				shas.Set(k, textSHA(py.Strip(sections.S(k)))[:16])
			}
		}
		doc = py.Encode(shas, py.Format{Item: ", ", Key: ": ", Sort: true})
	}
	rows, _ := parseArtifacts(sections.S(artSection))
	return py.Obj("status", props.V("status"), "assignee", props.V("assignee"), "ua_sha", textSHA(sections.S(uaSection)),
		"art_sha", artSHA(rows), "doc_shas", doc)
}

// docChanges is the names of the project-note sections whose text differs between two noteValues (added and removed ones
// too); empty when either side has no doc_shas (a task note, or a note_seen written before doc_shas existed).
func docChanges(seen, cur *Obj) []string {
	if !py.Truthy(seen.V("doc_shas")) || !py.Truthy(cur.V("doc_shas")) {
		return nil
	}
	load := func(v any) *Obj {
		text, ok := v.(string)
		if !ok {
			py.Raise("TypeError", "the JSON object must be str, bytes or bytearray, not %s", py.TypeName(v))
		}
		shas, err := py.Decode(text)
		if err != nil {
			py.Raise("JSONDecodeError", "%s", err)
		}
		return py.Dict(shas)
	}
	old, now := load(seen.V("doc_shas")), load(cur.V("doc_shas"))
	names := map[string]bool{}
	for _, k := range append(slices.Clone(old.Keys()), now.Keys()...) {
		if !py.Equal(old.V(k), now.V(k)) {
			names[k] = true
		}
	}
	return sortedKeys(names)
}

func pairOf(values *Obj) [2]any { return [2]any{values.V("status"), values.V("assignee")} }

func samePair(a, b [2]any) bool { return py.Equal(a[0], b[0]) && py.Equal(a[1], b[1]) }

func requireV3(state any, path string) error {
	if o, ok := state.(*Obj); !ok || !py.Equal(o.V("schema_version"), schemaVersion) {
		return fail("%s is not a schema_version %d state", path, schemaVersion)
	}
	return nil
}
