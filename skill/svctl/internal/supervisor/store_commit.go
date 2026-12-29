package supervisor

import (
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func cmdCommit(a args.Values) (int, error) {
	statePath := a.S("state")
	var result *Obj
	// The lock is held from the read to the last note write, so that a commit started meanwhile sees the new rev and fails.
	err := withDirLock(py.Dir(py.AbsPath(statePath)), func() error {
		current, err := readJSON(statePath)
		if err != nil {
			return err
		}
		if err := requireV3(current, statePath); err != nil {
			return err
		}
		c, err := prepareCommit(statePath, a.S("candidate"), a.V("notes"), current.(*Obj))
		if err != nil {
			return err
		}
		result, err = c.write()
		return err
	})
	if err != nil {
		return 0, err
	}
	printJSON(result)
	return 0, nil
}

// opsArg reads the --notes file, which is optional (nil).
func opsArg(path any) (*Obj, error) {
	name, _ := path.(string)
	if name == "" {
		return py.NewObject(), nil
	}
	v, err := readJSON(name)
	if err != nil {
		return nil, err
	}
	ops, ok := v.(*Obj)
	if ok {
		for _, uid := range ops.Keys() {
			list, isList := ops.V(uid).([]any)
			ok = ok && isList && !slices.ContainsFunc(list, func(op any) bool { _, isObj := op.(*Obj); return !isObj })
		}
	}
	if !ok {
		return nil, fail("--notes must be a JSON object {uid: [op, ...]}")
	}
	return ops, nil
}

func numberedOps(raw, candidate, base, view *Obj) (*Obj, error) {
	next := max(nextUANumber(view), intAt(dictOrEmpty(candidate.V("supervisor")), "last_action_number", 0)+1)
	artLast := py.NewObject()
	for _, key := range []string{"tasks", "history"} {
		for _, item := range objects(itemsAt(candidate, key)) {
			last := intAt(item, "last_artifact_number", 0)
			if uid, ok := item.V("uid").(string); ok {
				artLast.Set(uid, max(intAt(artLast, uid, 0), last))
			}
		}
	}
	for _, uid := range raw.Keys() {
		_, body, _ := parseFrontmatter(base.S(uid))
		rows, _ := parseArtifacts(parseSections(body).S(artSection))
		last := intAt(artLast, uid, 0)
		for _, row := range objects(rows) {
			last = max(last, toInt(row.At("n")))
		}
		artLast.Set(uid, last)
	}
	return numberNoteOps(raw, next, artLast)
}

// projectTags is the tags a project gives its tasks: its project_tag (a list, or a string of tags split by spaces or
// commas) without `#` and the management tags, as the plugin reads it.
func projectTags(value any) []string {
	items, ok := value.([]any)
	if !ok {
		items = []any{value}
	}
	tags := []string{}
	for _, v := range items {
		text, _ := v.(string)
		for _, tag := range strings.FieldsFunc(text, func(r rune) bool { return r == ',' || py.IsSpace(r) }) {
			tag = strings.TrimLeft(tag, "#")
			if tag != "" && !slices.Contains(noteTags["project"], tag) && !slices.Contains(tags, tag) {
				tags = append(tags, tag)
			}
		}
	}
	return tags
}

// fillParentTitles gives each create op with a parent the parent note's title (parent_title) and project_tag
// (parent_tags), from a create op of the same commit or the note in the vault, so the new note's parent link shows the
// project's name and the note has the project's tags. The ops are journaled with them.
func fillParentTitles(ops, notes *Obj) {
	titles := py.NewObject()
	var creates []*Obj
	for _, uid := range ops.Keys() {
		for _, op := range objects(py.Items(ops.V(uid))) {
			if op.V("op") == "create" {
				titles.Set(uid, op.V("title"))
				creates = append(creates, op)
			}
		}
	}
	for _, op := range creates {
		v := op.V("parent")
		if !py.Truthy(v) {
			continue
		}
		parent, isText := v.(string)
		switch v.(type) {
		case []any, *Obj:
			py.Raise("TypeError", "unhashable type: '%s'", py.TypeName(v))
		}
		props := py.NewObject()
		if isText {
			props, _, _ = parseFrontmatter(notes.S(parent))
		}
		if !py.Truthy(op.V("parent_title")) {
			title := props.V("title")
			if isText {
				title = py.Or(titles.V(parent), title)
			}
			if text, _ := title.(string); py.Strip(text) != "" {
				op.Set("parent_title", py.Strip(text))
			}
		}
		if tags := projectTags(props.V("project_tag")); !op.Has("parent_tags") && len(tags) > 0 {
			op.Set("parent_tags", py.List(tags))
		}
	}
}

// commit is what one commit writes. The texts are kept by uid: base is what the notes were (nil without a note), after
// what they become.
type commit struct {
	statePath, vault, now string
	rev                   int
	conf                  *Obj              // `## Note props`
	paths                 map[string]string // of the notes, by uid
	base, after           *Obj
	ops, opsAll           *Obj // the ops of the caller, and those with the ops that commit adds
	props                 map[string]*Obj
	newIDs                map[string][]string
	seen                  *Obj // what each note showed when its last change was handled
	viewCand, viewNew     *Obj
	stateNew              *Obj
	written               []string // the uids to write
	deferred              []string // the uids whose props are left for the next scan
	problems, warnings    []string
}

// prepareCommit reads the candidate and works out the new state and notes. It writes only what the last commit left
// unwritten.
func prepareCommit(statePath, candidatePath string, notesPath any, current *Obj) (*commit, error) {
	c := &commit{statePath: statePath, now: nowText(), paths: map[string]string{}, base: py.NewObject(), after: py.NewObject(),
		props: map[string]*Obj{}, newIDs: map[string][]string{}, seen: py.NewObject()}
	var err error
	if c.conf, err = notePropsFor(statePath); err != nil {
		return nil, err
	}
	vault, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		return nil, err
	}
	c.vault = vault
	v, err := readJSON(candidatePath)
	if err != nil {
		return nil, err
	}
	candidate, ok := v.(*Obj)
	if !ok {
		return nil, fail("candidate must be a JSON object")
	}
	if removed := removedFormErrors(candidate); len(removed) > 0 {
		return nil, failLines(removed)
	}
	raw, err := opsArg(notesPath)
	if err != nil {
		return nil, err
	}
	c.rev = toInt(current.At("rev")) + 1

	// 1. Re-apply the last commit's note writes that did not happen.
	carried, warnings, err := replayJournal(current, vault, texts, uids)
	if err != nil {
		return nil, err
	}
	c.warnings = warnings

	// 2. Locate the notes and check the acks the supervisor copied into note_seen.
	if err := c.locate(raw, texts, uids); err != nil {
		return nil, err
	}
	for _, uid := range uids.Keys() {
		c.base.Set(uid, texts.V(c.paths[uid]))
	}
	for _, uid := range raw.Keys() {
		c.base.Set(uid, texts.V(c.paths[uid]))
	}
	seenStore, err := c.checkSeen(current, candidate)
	if err != nil {
		return nil, err
	}
	c.seen = seenStore.Copy()
	for _, entry := range objects(carried) {
		c.seen.Set(py.Str(entry.At("uid")), entry.V("before"))
	}

	// 3. Apply the ops in memory.
	notes := notesByUID(texts, uids)
	viewCur := joinView(current, notes)
	if c.ops, err = numberedOps(raw, candidate, c.base, viewCur); err != nil {
		return nil, err
	}
	fillParentTitles(c.ops, notes)
	c.after.Update(c.base)
	for _, uid := range c.ops.Keys() {
		text, ids, problems, err := applyNoteOps(c.base.S(uid), c.ops.L(uid), c.now, c.rev)
		if err != nil {
			return nil, err
		}
		c.after.Set(uid, text)
		c.newIDs[uid] = ids
		c.addProblems(uid, problems)
	}
	notesAfter := notes.Copy()
	for _, uid := range c.after.Keys() {
		if text := c.after.S(uid); text != "" {
			notesAfter.Set(uid, text)
		}
	}

	// 4. Views and validation.
	c.viewCand = joinView(candidate, notesAfter)
	if c.viewNew, err = nextState(viewCur, c.viewCand, c.now); err != nil {
		return nil, err
	}

	// 5. Note props, including the tasks this commit archives (they are stubs in viewNew).
	costLogs, err := c.deriveProps(current)
	if err != nil {
		return nil, err
	}

	// 6. Storage form, the ops commit itself adds, note_seen and the journal.
	if c.stateNew, c.opsAll, err = splitView(c.viewCand, c.viewNew, c.ops); err != nil {
		return nil, err
	}
	for _, uid := range costLogs.Keys() {
		c.opsAll.Set(uid, append(slices.Clone(c.opsAll.L(uid)), costLogs.V(uid)))
	}
	if err := c.checkReports(); err != nil {
		return nil, err
	}
	if err := c.applyAddedOps(); err != nil {
		return nil, err
	}
	c.recordNotes(candidate, seenStore, carried)
	for _, uid := range c.written {
		notesAfter.Set(uid, c.after.V(uid))
	}
	if errs := storageErrors(c.stateNew, notesAfter); len(errs) > 0 {
		return nil, failLines(errs)
	}
	return c, nil
}

func (c *commit) addProblems(uid string, problems []string) {
	for _, p := range problems {
		c.problems = append(c.problems, c.paths[uid]+": "+p)
	}
}

// change sets props of a note; false when its frontmatter does not allow it, which is only reported.
func (c *commit) change(uid string, changes *Obj) bool {
	text, err := setProps(c.after.S(uid), changes)
	if err != nil {
		c.addProblems(uid, []string{fmt.Sprintf("props not written (%s)", err)})
		return false
	}
	c.after.Set(uid, text)
	merged := c.props[uid].Copy()
	merged.Update(changes)
	c.props[uid] = merged
	return true
}

func (c *commit) locate(raw, texts, uids *Obj) error {
	for _, uid := range uids.Keys() {
		c.paths[uid] = uids.L(uid)[0].(string)
	}
	for _, uid := range raw.Keys() {
		creates, given := 0, any(nil)
		for _, op := range slices.Backward(objects(raw.L(uid))) {
			switch op.V("op") {
			case "create":
				creates++
			case "assign_uid":
				given = op.V("path")
			}
		}
		if creates > 1 {
			return fail("note %s: %d create ops; reserve one uid per note with new-note --count", uid, creates)
		}
		if creates > 0 && (uids.Has(uid) || py.Exists(py.Join(c.vault, newNotePath(uid)))) {
			return fail("note %s already exists; reserve a new uid with new-note", uid)
		}
		if rels := uids.L(uid); len(rels) > 1 {
			return fail("note uid %s is used by %s", uid, py.ReprV(rels))
		}
		if _, known := c.paths[uid]; known {
			continue
		}
		if path, ok := given.(string); ok && texts.Has(path) {
			c.paths[uid] = path
		} else if creates > 0 {
			c.paths[uid] = newNotePath(uid)
		} else {
			return fail("note %s not found in %s", uid, c.vault)
		}
	}
	return nil
}

// checkSeen returns {uid: note_seen} of the candidate. A note_seen that the candidate changed has to be what the note
// shows now.
func (c *commit) checkSeen(current, candidate *Obj) (*Obj, error) {
	store := py.NewObject()
	for _, key := range []string{"tasks", "projects", "history"} {
		old := objects(itemsAt(current, key))
		for _, v := range itemsAt(candidate, key) {
			item := py.Dict(v)
			seen := item.V("note_seen")
			if seen == nil {
				continue
			}
			uid := item.S("uid")
			if !store.Has(uid) {
				store.Set(uid, seen)
			}
			prev := withID(old, item.V("id")).V("note_seen")
			if py.Equal(seen, prev) {
				continue
			}
			values := noteValuesOf(c.base.S(uid))
			changed := values == nil
			for _, k := range seenKeys {
				if changed {
					break
				}
				now := py.Dict(seen).V(k)
				// An ack keeps the previous art_sha / doc_shas when it leaves that section change for the next scan.
				kept := (k == "art_sha" || k == "doc_shas") && py.Equal(now, dictOrEmpty(prev).V(k))
				changed = !py.Equal(values.V(k), now) && !kept
			}
			if changed {
				return nil, fail("note %s changed after notes-scan; run notes-scan again and rebuild the candidate", py.Str(item.V("uid")))
			}
		}
	}
	return store, nil
}

// noteValuesOf is noteValues of a note that may be missing ("").
func noteValuesOf(text string) *Obj {
	if text == "" {
		return nil
	}
	return noteValues(text)
}

func indexByID(items []*Obj) *Obj {
	out := py.NewObject()
	for _, item := range items {
		out.Set(py.Str(item.At("id")), item)
	}
	return out
}

func objectsOf(o *Obj, key string) []*Obj { return objects(py.Items(o.At(key))) }

// deriveProps sets the props of the notes, and returns the log op for each finished task whose cost is unknown.
func (c *commit) deriveProps(current *Obj) (costLogs *Obj, err error) {
	type target struct {
		kind          string
		item, workers *Obj
	}
	live := indexByID(objectsOf(c.viewNew, "tasks"))
	workersNew, workersCand := indexByID(objectsOf(c.viewNew, "workers")), indexByID(objectsOf(c.viewCand, "workers"))
	var targets []target
	var archived []*Obj
	for _, t := range objectsOf(c.viewNew, "tasks") {
		targets = append(targets, target{"task", t, workersNew})
	}
	for _, p := range objects(itemsAt(c.viewNew, "projects")) {
		targets = append(targets, target{"project", p, py.NewObject()})
	}
	for _, t := range objectsOf(c.viewCand, "tasks") {
		if !live.Has(py.Str(t.At("id"))) {
			targets = append(targets, target{"task", t, workersCand})
			archived = append(archived, t)
		}
	}
	for _, t := range targets {
		c.deriveNoteProps(t.kind, t.item, t.workers)
	}
	// Unlike status / assignee, the start is written on a held or deferred note too: it happens in one commit only.
	for _, t := range targets {
		uid := t.item.S("uid")
		if c.after.S(uid) != "" && justStarted(t.kind, t.item, t.workers, current) && !py.Truthy(c.frontmatter(uid).V("started_at")) {
			c.change(uid, py.Obj("started_at", formatNow(c.now, c.conf.S("now_format"))))
		}
	}
	// The worker records leave the state with this commit, so the cost of a finished task is read here.
	costLogs = py.NewObject()
	for _, task := range archived {
		uid := task.S("uid")
		if c.after.S(uid) == "" {
			continue
		}
		changes, log := agentCostChanges(task, workersCand, c.frontmatter(uid), noteLang(task.V("request")))
		if changes.Len() > 0 && !c.change(uid, changes) {
			continue
		}
		if log != nil {
			costLogs.Set(uid, py.Obj("op", "log", "id", fmt.Sprintf("sv-log-r%d-cost", c.rev), "text", log))
		}
	}
	taskUIDs := map[string]bool{}
	for _, key := range []string{"tasks", "history"} {
		for _, t := range objects(itemsAt(c.viewNew, key)) {
			taskUIDs[t.S("uid")] = true
		}
	}
	// A task note created without a task waits for the user to delegate it (a chat request or a proposal, references/intake-launch.md 6.1).
	var loose []string
	for _, uid := range c.ops.SortedKeys() {
		for _, op := range objects(c.ops.L(uid)) {
			if op.V("op") == "create" && op.V("kind") == "task" && !taskUIDs[uid] && pairOf(op) != [2]any{"backlog", "user"} {
				loose = append(loose, uid)
			}
		}
	}
	if loose != nil {
		return nil, fail("note %s: a task note created without a task must be backlog / user "+
			"(references/intake-launch.md 6.1, From this chat)", strings.Join(loose, ", "))
	}
	ids := idProps(c.viewNew)
	for _, uid := range ids.Keys() {
		text := c.after.S(uid)
		if text == "" {
			continue
		}
		wanted := ids.O(uid)
		if taskUIDs[uid] {
			wanted = wanted.Copy("subtasks", subtaskProgress(text))
		}
		if changes := idChanges(text, wanted); changes.Len() > 0 {
			c.change(uid, changes)
		}
	}
	return costLogs, nil
}

func (c *commit) frontmatter(uid string) *Obj {
	props, _, _ := parseFrontmatter(c.after.S(uid))
	return props
}

func (c *commit) sections(uid string) *Obj {
	_, body, _ := parseFrontmatter(c.after.S(uid))
	return parseSections(body)
}

func (c *commit) deriveNoteProps(kind string, item, workers *Obj) {
	uid := item.S("uid")
	if c.after.S(uid) == "" {
		return
	}
	derived, ok := noteProps(kind, item, workers)
	cur := pairOf(noteValues(c.after.S(uid)))
	if !ok && cur[0] == "waiting" {
		return
	}
	if seen := c.seen.V(uid); seen != nil && c.base.S(uid) != "" && !samePair(pairOf(noteValues(c.base.S(uid))), pairOf(py.Dict(seen))) {
		if ok {
			c.deferred = append(c.deferred, uid)
		}
		return
	}
	fm := c.frontmatter(uid)
	changes := py.NewObject()
	// `external` goes only with waiting: a card dragged out of that column becomes the user's, a held one too.
	if cur[1] == "external" && (!ok || derived[0] != "waiting") {
		changes.Set("assignee", "user")
	}
	var waitingFor any
	if ok {
		status := derived[0]
		if !py.Equal(status, cur[0]) {
			changes.Set("status", status)
			if status != "done" && status != "archived" {
				changes.Update(resetProps(fm, c.conf))
			}
		}
		// A time is set when the note reaches done / archived, also when the user moved it there first; a fixed value
		// (e.g. para) is always written.
		dates := dateProps(status, c.now, c.conf)
		for _, k := range dates.Keys() {
			isTime := c.conf.O(status).V(k) == "{now}"
			if v := dates.V(k); !py.Equal(fm.V(k), v) && !(isTime && py.Truthy(fm.V(k))) {
				changes.Set(k, v)
			}
		}
		if derived[1] != "" && !py.Equal(derived[1], cur[1]) {
			changes.Set("assignee", derived[1])
		}
		if derived == externalPair {
			waitingFor = externalWait(item, workers)
		}
	}
	if !py.Equal(fm.V("waiting_for"), waitingFor) {
		changes.Set("waiting_for", waitingFor)
	}
	if changes.Len() > 0 {
		c.change(uid, changes)
	}
}

// added is the ops of a note that commit itself added.
func (c *commit) added(uid string) []any {
	all := c.opsAll.L(uid)
	return all[min(len(c.ops.L(uid)), len(all)):]
}

// taskName is the id of the live task with this note, else the uid.
func (c *commit) taskName(uid string) string {
	name := uid
	for _, t := range objectsOf(c.viewNew, "tasks") {
		if t.S("uid") == uid {
			name = py.Str(t.At("id"))
		}
	}
	return name
}

func hasOp(ops []any, name string) bool {
	return slices.ContainsFunc(objects(ops), func(op *Obj) bool { return op.V("op") == name })
}

func (c *commit) checkReports() error {
	// The completion ask points the user at 完了報告, so the commit that adds it must write the grounds.
	var unreported []string
	for _, uid := range c.opsAll.Keys() {
		asks := slices.ContainsFunc(objects(c.added(uid)), func(op *Obj) bool {
			return op.V("op") == "ua_add" && py.Dict(op.At("ua")).V("detector") == "task_done"
		})
		if asks && !hasOp(c.ops.L(uid), "report_set") {
			unreported = append(unreported, c.taskName(uid))
		}
	}
	if unreported != nil {
		slices.Sort(unreported)
		return fail("the work of %s is finished: add report_set {text} with the grounds "+
			"for completion to the ops of its note (references/state-change-details.md, Completion report)", strings.Join(unreported, ", "))
	}
	workers := indexByID(objectsOf(c.viewNew, "workers"))
	for _, t := range objectsOf(c.viewNew, "tasks") {
		uid := t.S("uid")
		// A member of a batch gets no completion ask, but its report is read the same way.
		if !hasOp(c.ops.L(uid), "report_set") || !workFinished(t, workers) {
			continue
		}
		sections := c.sections(uid)
		if lacking := criteriaNotIn(sections.V(doneWhenSection), sections.S(reportSection)); len(lacking) > 0 {
			lines := []string{fmt.Sprintf("report_set of %s lacks these done criteria of its note; give each "+
				"with its result and evidence (references/state-change-details.md, Completion report):", py.Str(t.At("id")))}
			for _, criterion := range lacking {
				lines = append(lines, "  "+criterion)
			}
			return failLines(lines)
		}
	}
	return nil
}

func (c *commit) applyAddedOps() error {
	for _, uid := range c.opsAll.Keys() {
		extra := c.added(uid)
		if len(extra) == 0 || c.after.S(uid) == "" {
			continue
		}
		text, ids, problems, err := applyNoteOps(c.after.S(uid), extra, c.now, c.rev)
		if err != nil {
			return err
		}
		c.after.Set(uid, text)
		c.newIDs[uid] = append(c.newIDs[uid], ids...)
		c.addProblems(uid, problems)
	}
	var hidden []string
	for _, uid := range c.opsAll.Keys() {
		if c.base.S(uid) == "" || c.after.S(uid) == "" {
			continue
		}
		for _, title := range hiddenSections(c.base.S(uid), c.after.S(uid)) {
			hidden = append(hidden, fmt.Sprintf("%s: the text of an op hides `## %s`", c.paths[uid], title))
		}
	}
	if hidden != nil {
		return failLines(append(hidden, "close the code fence, and put `<!--` into a code span"))
	}
	var marked []string
	for _, uid := range c.after.SortedKeys() {
		if text := c.after.S(uid); text == "" || text == c.base.S(uid) {
			continue
		}
		c.written = append(c.written, uid)
		for _, ua := range objects(parseUserActions(c.sections(uid).S(uaSection))) {
			if uaOpen(ua) && py.Truthy(ua.At("done_marked")) && py.Truthy(ua.At("id")) {
				marked = append(marked, c.taskName(uid)+" "+py.Str(ua.At("id")))
			}
		}
	}
	if marked != nil {
		return fail("the user checked %s on %s: ack them (ua_ack) in this candidate "+
			"(references/user-actions.md, Done mark)", uaDoneOption, strings.Join(marked, ", "))
	}
	return nil
}

// recordNotes puts note_seen, the note paths, and the journal into the new state.
func (c *commit) recordNotes(candidate, seenStore *Obj, carried []any) {
	newSeen := py.NewObject()
	for _, uid := range c.written {
		values, old := noteValues(c.after.S(uid)), noteValuesOf(c.base.S(uid))
		v := c.seen.V(uid)
		if v == nil || values == nil {
			newSeen.Set(uid, objOrNil(values))
			continue
		}
		seen := py.Dict(v)
		merged := seen.Copy()
		// A status the user set and no scan has handled yet stays unseen, on a held note too.
		if old == nil || samePair(pairOf(old), pairOf(seen)) {
			merged.Update(py.Obj("status", values.V("status"), "assignee", values.V("assignee")))
		}
		// Our own section writes are acked, a user's unhandled section change is left for the next scan.
		for _, key := range []string{"ua_sha", "art_sha", "doc_shas"} {
			if old == nil || seen.V(key) == nil || py.Equal(old.V(key), seen.V(key)) {
				merged.Set(key, values.V(key))
			}
		}
		newSeen.Set(uid, merged)
	}
	candTasks := objects(itemsAt(candidate, "tasks"))
	for _, key := range []string{"tasks", "projects", "history"} {
		for _, item := range objects(itemsAt(c.stateNew, key)) {
			uid := item.S("uid")
			if key == "history" && !item.Has("note_seen") && py.Equal(withID(candTasks, item.At("id")).V("uid"), item.V("uid")) {
				item.Set("note_seen", seenStore.V(uid))
			}
			if newSeen.Has(uid) {
				item.Set("note_seen", newSeen.V(uid))
			}
			if path, ok := c.paths[uid]; ok && key != "history" {
				item.Set("note", path)
			}
		}
	}
	entries := slices.Clone(carried)
	for _, uid := range c.written {
		var before any
		if text := c.base.S(uid); text != "" {
			before = textSHA(text)
		}
		entries = append(entries, py.Obj("uid", uid, "path", c.paths[uid], "before", c.seen.V(uid), "after", newSeen.V(uid),
			"ops", append([]any{}, c.opsAll.L(uid)...), "props", c.props[uid].Copy(), "new_ids", py.List(c.newIDs[uid]),
			"before_sha", before, "after_sha", textSHA(c.after.S(uid)), "tries", 0, "at", c.now, "rev", c.rev))
	}
	var journal any
	if len(entries) > 0 {
		journal = py.Obj("rev", c.rev, "entries", entries)
	}
	py.Dict(c.stateNew.At("supervisor")).Set("note_journal", journal)
}

// write is step 7: state.json (with the journal) first, then the notes. A note that cannot be written is reported, and
// the next commit writes it from the journal.
func (c *commit) write() (*Obj, error) {
	result, err := writeState(c.statePath, c.stateNew)
	if err != nil {
		return nil, err
	}
	var written, failed, deferred []string
	for _, uid := range c.written {
		err := c.writeNote(uid)
		var bad *py.UnicodeError
		switch {
		case errors.As(err, &bad):
			return nil, err
		case err != nil:
			failed = append(failed, c.paths[uid])
		default:
			written = append(written, c.paths[uid])
		}
	}
	for _, uid := range c.deferred {
		deferred = append(deferred, c.paths[uid])
	}
	result.Update(py.Obj("notes_written", py.List(written), "notes_deferred", py.List(deferred), "notes_failed", py.List(failed),
		"note_problems", py.List(c.problems)))
	if len(c.warnings) > 0 {
		result.Set("warnings", py.List(c.warnings))
	}
	return result, nil
}

func (c *commit) writeNote(uid string) error {
	target := py.Join(c.vault, c.paths[uid])
	var now any
	if py.Exists(target) {
		text, err := py.ReadText(target)
		if err != nil {
			return err
		}
		now = text
	} else if c.base.S(uid) != "" {
		return &os.PathError{Op: "open", Path: target, Err: os.ErrNotExist}
	}
	text := c.after.S(uid)
	if !py.Equal(now, c.base.V(uid)) {
		// The user saved the note meanwhile: build on what is there now.
		found, _ := now.(string)
		var err error
		if text, _, _, err = applyNoteOps(found, c.opsAll.L(uid), c.now, c.rev); err != nil {
			return err
		}
		if props := c.props[uid]; props.Len() > 0 {
			seen := noteValues(text)
			if v := c.seen.V(uid); py.Truthy(v) {
				seen = py.Dict(v)
			}
			if found == "" {
				found = text
			}
			if samePair(pairOf(noteValues(found)), pairOf(seen)) {
				if text, err = setProps(text, props); err != nil {
					return err
				}
			}
		}
	}
	return writeNote(target, text)
}
