package supervisor

import (
	"fmt"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// doneMarkOf reports whether the text has a rev mark of `rev`: `\bdone=\S+ r<rev>(?=[ \t])` or `"r":<rev>[,}]`.
func doneMarkOf(text, rev string) bool {
	for i := 0; ; i++ {
		at := strings.Index(text[i:], "done=")
		if at < 0 {
			break
		}
		i += at
		if before, _ := utf8.DecodeLastRuneInString(text[:i]); i > 0 && py.IsWord(before) {
			continue
		}
		rest := text[i+len("done="):]
		// The mark ends at the first whitespace, because a space has to follow it.
		end := strings.IndexFunc(rest, py.IsSpace)
		if end <= 0 {
			continue
		}
		if after, ok := strings.CutPrefix(rest[end:], " r"+rev); ok && after != "" && strings.IndexByte(" \t", after[0]) >= 0 {
			return true
		}
	}
	return strings.Contains(text, `"r":`+rev+",") || strings.Contains(text, `"r":`+rev+"}")
}

// journalReflected is true when the note (nil when missing) already shows a journal entry's write (3.5 step 1): its sha
// is after_sha, one of the block ids it created exists, one of its rev marks exists, its props are the written after
// values, or the note is not the one before the write any more and its ops have nothing left to change (the user moved
// the card since). Block ids that existed before the write are not in new_ids, so they never count.
func journalReflected(v any, entry *Obj, rev any) bool {
	text, ok := v.(string)
	if !ok {
		return false
	}
	sha := textSHA(text)
	if py.Equal(sha, entry.V("after_sha")) {
		return true
	}
	lines := strings.Split(text, "\n")
	for _, id := range itemsAt(entry, "new_ids") {
		if hasBlock(lines, py.Strings([]any{id})[0]) {
			return true
		}
	}
	if doneMarkOf(text, py.Str(rev)) {
		return true
	}
	after, before := pairOf(dictOrEmpty(entry.V("after"))), pairOf(dictOrEmpty(entry.V("before")))
	if !samePair(after, before) && samePair(pairOf(noteValues(text)), after) {
		return true
	}
	if old := entry.V("before_sha"); old == nil || py.Equal(old, sha) {
		return false
	}
	out, _, _, err := applyNoteOps(text, itemsAt(entry, "ops"), py.Str(entry.At("at")), rev)
	return err == nil && out == text
}

// numberNoteOps fills the user action ids and artifact numbers the supervisor left out (3.5 step 3). ops is {uid: [op]},
// nextUA the first free action number (UA- for user actions, AA- for requests to the agent), artLast {uid: highest
// artifact number used}. It returns new ops.
func numberNoteOps(ops *Obj, nextUA int, artLast *Obj) (*Obj, error) {
	out := py.NewObject()
	setID := func(op *Obj, key, prefix string) {
		if !op.Has(key) {
			op.Set(key, py.NewObject())
		}
		item, ok := op.V(key).(*Obj)
		if !ok {
			py.Raise("TypeError", "'%s' object does not support item assignment", py.TypeName(op.V(key)))
		}
		item.Set("id", fmt.Sprintf("%s-%04d", prefix, nextUA))
		nextUA++
	}
	for _, uid := range ops.SortedKeys() {
		last := intAt(artLast, uid, 0)
		filled := py.DeepCopy(py.Items(ops.V(uid))).([]any)
		for _, op := range objects(filled) {
			name := op.S("op")
			if (name == "st_add" || name == "st_adopt") && !py.Truthy(dictOrEmpty(op.V("st")).V("id")) {
				setID(op, "st", "ST")
			}
			if ua := op.V("ua"); (name == "ua_add" || name == "ua_adopt") && !py.Truthy(dictOrEmpty(ua).V("id")) {
				prefix := "UA"
				if name == "ua_adopt" || dictOrEmpty(ua).V("kind") == "req" {
					prefix = "AA"
				}
				setID(op, "ua", prefix)
			}
			if (name == "art_add" || name == "art_replace_group") && py.Truthy(op.V("items")) {
				for _, item := range objects(py.Items(op.V("items"))) {
					if !item.Has("n") {
						last++
						item.Set("n", last)
					}
					if _, isBool := item.V("n").(bool); isBool || py.IsInt(item.V("n")) {
						last = max(last, toInt(item.V("n")))
					}
				}
			}
		}
		out.Set(uid, filled)
	}
	return out, nil
}

// freeUID is the note uid of time t, one second later while taken.
func freeUID(t py.Time, taken map[string]bool) string {
	for {
		uid := t.Format("20060102_150405")
		if !taken[uid] {
			return uid
		}
		t.Time = t.Add(time.Second)
	}
}

func prURLs(task *Obj) []string {
	urls := []string{}
	for _, a := range objects(itemsAt(task, "artifacts")) {
		if url, ok := a.V("url").(string); ok && a.V("kind") == "pr" && !slices.Contains(urls, url) {
			urls = append(urls, url)
		}
	}
	return urls
}

// withID is the last of the objects with this id, nil without one.
func withID(items []*Obj, id any) *Obj {
	for _, o := range slices.Backward(items) {
		if py.Equal(o.V("id"), id) {
			return o
		}
	}
	return nil
}

// newPRURLs is (task id, url) for every pr artifact url in the candidate that the same task does not have in current.
func newPRURLs(current, candidate *Obj) [][2]string {
	old := objects(itemsAt(current, "tasks"))
	found := [][2]string{}
	for _, task := range objects(itemsAt(candidate, "tasks")) {
		have := prURLs(withID(old, task.V("id")))
		for _, url := range prURLs(task) {
			if !slices.Contains(have, url) {
				found = append(found, [2]string{task.S("id"), url})
			}
		}
	}
	return found
}

func followUpLabel(artifact *Obj, url string) string {
	if label := artifact.S("label"); py.Strip(label) != "" {
		return label
	}
	if m := prURLRE.Match(url); m != nil {
		return fmt.Sprintf("%s/%s#%s", m.Group(1), m.Group(2), m.Group(3))
	}
	return url
}

// followUpActions is the new follow-up user actions for one pr url of a task. It does not modify state. A rule whose
// (rule, url) pair the task already has is skipped, and so is every pr_closed rule when closed.
func followUpActions(state *Obj, taskID any, url string, rules []any, now string, closed bool) ([]any, error) {
	var task, artifact *Obj
	for _, t := range slices.Backward(objects(itemsAt(state, "tasks"))) {
		if py.Equal(t.V("id"), taskID) {
			task = t
		}
	}
	if task == nil {
		return nil, fail("task %s not found", py.Str(taskID))
	}
	for _, a := range slices.Backward(objects(itemsAt(task, "artifacts"))) {
		if a.V("kind") == "pr" && a.V("url") == url {
			artifact = a
		}
	}
	label := followUpLabel(artifact, url)
	var have []any
	for _, ua := range objects(itemsAt(task, "user_actions")) {
		if f := ua.O("follow_up"); f != nil && f.V("url") == url {
			have = append(have, f.V("rule"))
		}
	}
	next := nextUANumber(state)
	actions := []any{}
	for _, rule := range objects(rules) {
		if py.In(rule.At("id"), have...) || closed && rule.At("close_on") == "pr_closed" {
			continue
		}
		actions = append(actions, py.Obj(
			"id", fmt.Sprintf("UA-%04d", next),
			"description", strings.NewReplacer("{label}", label, "{url}", url).Replace(py.Str(rule.At("text"))),
			"since", now,
			"follow_up", py.Obj("rule", rule.At("id"), "url", url, "close_on", rule.At("close_on")),
		))
		next++
	}
	return actions, nil
}

func entryRev(entry, journal *Obj) any {
	rev := journal.At("rev")
	// An entry carried over after a failed write keeps the rev of the commit that made its ops (ids and marks).
	if entry.Has("rev") {
		return entry.V("rev")
	}
	return rev
}

func createsNote(entry *Obj) bool {
	return slices.ContainsFunc(objects(itemsAt(entry, "ops")), func(op *Obj) bool { return op.V("op") == "create" })
}

// noteOf is the path of the note with this uid: the one in the vault, else the given one.
func noteOf(uids *Obj, uid, path any) any {
	if name, ok := uid.(string); ok {
		if rels := uids.L(name); len(rels) > 0 {
			return rels[0]
		}
	}
	return path
}

// lastJournal is the journal of the last commit, nil when it is empty or belongs to another rev.
func lastJournal(state *Obj) *Obj {
	journal := dictOrEmpty(dictOrEmpty(state.V("supervisor")).V("note_journal"))
	if journal.Len() == 0 || !py.Equal(journal.V("rev"), state.V("rev")) {
		return nil
	}
	return journal
}

// unreflected is the journal entries of the last commit whose notes do not show their write yet, in journal order.
func unreflected(state, texts, uids *Obj) []*Obj {
	journal := lastJournal(state)
	var out []*Obj
	for _, e := range objects(itemsAt(journal, "entries")) {
		rel, _ := noteOf(uids, e.V("uid"), e.V("path")).(string)
		if !journalReflected(texts.V(rel), e, entryRev(e, journal)) {
			out = append(out, e)
		}
	}
	return out
}

// pendingEntries is the first unreflected journal entry of each note, by uid (its before values are what the note still
// shows).
func pendingEntries(state, texts, uids *Obj) *Obj {
	pending := py.NewObject()
	for _, entry := range unreflected(state, texts, uids) {
		if uid, ok := entry.V("uid").(string); ok && !pending.Has(uid) {
			pending.Set(uid, entry)
		}
	}
	return pending
}

// replayJournal re-applies each unreflected entry of the last commit once (3.5 step 1). It returns the entries to carry
// over, and changes texts and uids to what it wrote.
func replayJournal(state *Obj, vault string, texts, uids *Obj) (carried []any, warnings []string, err error) {
	journal := lastJournal(state)
	for _, entry := range unreflected(state, texts, uids) {
		rev := entryRev(entry, journal)
		path, _ := noteOf(uids, entry.V("uid"), nil).(string)
		if path == "" {
			path = py.Str(entry.At("path"))
		}
		text, exists := texts.V(path).(string)
		if !exists && !createsNote(entry) {
			warnings = append(warnings, fmt.Sprintf("note %s: gone; dropped the unwritten changes of rev %s", path, py.Str(rev)))
			continue
		}
		newText, _, _, err := applyNoteOps(text, itemsAt(entry, "ops"), py.Str(py.Or(entry.V("at"), nowText())), rev)
		if err != nil {
			return nil, nil, err
		}
		if props := dictOrEmpty(entry.V("props")); props.Len() > 0 {
			shown := text
			if shown == "" {
				shown = newText
			}
			before := noteValues(newText)
			if v := entry.V("before"); py.Truthy(v) {
				before = py.Dict(v)
			}
			if samePair(pairOf(noteValues(shown)), pairOf(before)) {
				// A start the user corrected right after the commit is kept, not taken for an unwritten one.
				current, _, _ := parseFrontmatter(newText)
				if py.Truthy(current.V("started_at")) {
					props = props.Copy()
					props.Del("started_at")
				}
				if newText, err = setProps(newText, props); err != nil {
					return nil, nil, err
				}
			}
		}
		if err := writeNote(py.Join(vault, path), newText); err != nil {
			tries := intAt(entry, "tries", 0) + 1
			if tries >= 2 {
				warnings = append(warnings, fmt.Sprintf("note %s: dropped the unwritten changes of rev %s after %d tries (%s)",
					path, py.Str(rev), tries, errorText(err)))
			} else {
				carried = append(carried, entry.Copy("tries", tries, "rev", rev))
			}
			continue
		}
		texts.Set(path, newText)
		if uid, ok := entry.V("uid").(string); ok && !uids.Has(uid) {
			uids.Set(uid, []any{path})
		}
	}
	return carried, warnings, nil
}
