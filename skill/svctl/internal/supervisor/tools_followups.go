package supervisor

import (
	"errors"
	"fmt"
	"slices"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// readMergeReadyRules reads the `## Merge-ready` rules of the CLAUDE.md next to state.json; with errors, it warns and
// gives the defaults. A file that cannot be read panics, which `watch-vault` turns into a warning.
func readMergeReadyRules(statePath string) *Obj {
	text, err := claudeMDText(py.Join(supervisorDir(statePath), "CLAUDE.md"))
	if err != nil {
		if _, ok := errors.AsType[*py.UnicodeError](err); ok {
			py.Raise("UnicodeDecodeError", "%s", err)
		}
		py.Raise("OSError", "%s", errorText(err))
	}
	rules, errs := parseMergeReady(text)
	for _, e := range errs {
		fmt.Fprintf(Stderr, "warning: %s\n", e)
	}
	return rules
}

// addOps is ops.setdefault(uid, []).extend(added).
func addOps(ops *Obj, uid any, added []any) {
	key, ok := uid.(string)
	if !ok {
		py.Raise("TypeError", "the uid %s is no string", py.ReprV(uid))
	}
	list := ops.L(key)
	ops.Set(key, append(slices.Clone(list), added...))
}

// opsFile reads the ops file of --notes; one that does not exist yet has no ops.
func opsFile(path string) (*Obj, error) {
	if !py.Exists(path) {
		return py.NewObject(), nil
	}
	return opsArg(path)
}

// cmdPrStatus turns one `pr-status:` message of sv-watch into note ops, appended to the --notes file of the candidate.
func cmdPrStatus(a args.Values) (int, error) {
	notesPath, statePath := a.S("notes"), a.S("state")
	if err := checkCandidatePath(notesPath, statePath); err != nil {
		return 0, err
	}
	taskID, url, status, title, err := parsePRStatusMessage(a.S("message"))
	if err != nil {
		return 0, err
	}
	state, err := readState(statePath)
	if err != nil {
		return 0, err
	}
	task := taskByID(state, taskID)
	if task == nil {
		return 0, fail("task %s is not live", taskID)
	}
	_, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		return 0, err
	}
	ops, err := opsFile(notesPath)
	if err != nil {
		return 0, err
	}
	uid := task.At("uid")
	key, _ := uid.(string)
	added, err := prStatusOps(taskID, notesByUID(texts, uids).S(key), url, status, nowText(), title)
	if err != nil {
		return 0, err
	}
	addOps(ops, uid, added)
	if err := writeAtomic(notesPath, jsonIndent(ops)+"\n"); err != nil {
		return 0, err
	}
	printJSON(emptyIfNil(added))
	return 0, nil
}

// emptyIfNil keeps a list that nothing was added to a list in JSON.
func emptyIfNil(list []any) []any {
	if list == nil {
		return []any{}
	}
	return list
}

func taskByID(state *Obj, id string) *Obj {
	for _, task := range objects(state.L("tasks")) {
		if py.Equal(task.V("id"), id) {
			return task
		}
	}
	return nil
}

func readFollowUpRules(claudeMDPath string) ([]any, error) {
	text, err := claudeMDText(claudeMDPath)
	if err != nil {
		return nil, err
	}
	rules, errs := parseFollowUps(text)
	if len(errs) > 0 {
		return nil, failLines(errs)
	}
	return rules, nil
}

func cmdValidateMergeReady(a args.Values) (int, error) {
	text, err := claudeMDText(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	rules, errs := parseMergeReady(text)
	if len(errs) > 0 {
		return 0, failLines(errs)
	}
	fmt.Fprintf(Stdout, "ok: %d repositories\n", rules.Len())
	return 0, nil
}

func cmdValidateFollowUps(a args.Values) (int, error) {
	rules, err := readFollowUpRules(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	fmt.Fprintf(Stdout, "ok: %d rules\n", len(rules))
	return 0, nil
}

// checkCandidatePath keeps a subcommand to the supervisor directory, because the guard does not see what it writes.
func checkCandidatePath(candidate, state string) error {
	real := locations.Real(candidate)
	if real == locations.Real(state) {
		return fail("--candidate %s is the state file; write follow-ups only to a candidate", candidate)
	}
	if dir := py.Dir(real); !py.IsFile(py.Join(dir, "state.json")) || !py.IsDir(py.Join(dir, ".supervisor")) {
		return fail("--candidate %s is not in a supervisor directory (no state.json and .supervisor/ next to it)", candidate)
	}
	return nil
}

func cmdFollowUps(a args.Values) (int, error) {
	manual := a.Given("task") || a.Given("url")
	switch {
	case manual && !(a.Given("task") && a.Given("url")):
		return 0, fail("--task and --url go together")
	case manual && a.S("state") != "":
		return 0, fail("--state cannot be combined with --task / --url")
	case !manual && a.S("state") == "":
		return 0, fail("--state is required unless --task and --url are given")
	}
	candidatePath, statePath, claudeMDPath := a.S("candidate"), a.S("state"), a.S("claude-md")
	if statePath == "" {
		statePath = py.Join(supervisorDir(candidatePath), "state.json")
	}
	if err := checkCandidatePath(candidatePath, statePath); err != nil {
		return 0, err
	}
	candidate, err := readJSON(candidatePath)
	if err != nil {
		return 0, err
	}
	if claudeMDPath == "" {
		claudeMDPath = py.Join(supervisorDir(statePath), "CLAUDE.md")
	}
	rules, err := readFollowUpRules(claudeMDPath)
	if err != nil {
		return 0, err
	}
	state, err := readState(statePath)
	if err != nil {
		return 0, err
	}

	// New pr rows are found in the views with the note ops applied, and the follow-up user actions are added to the ops
	// file as ua_add (the ops file is rewritten with its numbers filled).
	notesPath := a.S("notes")
	if notesPath == "" {
		return 0, fail("--notes is required with a schema_version %d state", schemaVersion)
	}
	if err := checkCandidatePath(notesPath, statePath); err != nil {
		return 0, err
	}
	rawOps, err := opsFile(notesPath)
	if err != nil {
		return 0, err
	}
	_, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		return 0, err
	}
	notes := notesByUID(texts, uids)
	current := joinView(state, notes)
	ops, err := numberedOps(rawOps, py.Dict(candidate), notes, current)
	if err != nil {
		return 0, err
	}
	now, after := nowText(), notes.Copy()
	rev, ok := py.ToInt(state.At("rev"))
	if !ok && ops.Len() > 0 {
		py.Raise("TypeError", "rev %s is no integer", py.ReprV(state.V("rev")))
	}
	for _, uid := range ops.Keys() {
		text, _, _, err := applyNoteOps(notes.S(uid), ops.L(uid), now, rev+1)
		if err != nil {
			return 0, err
		}
		after.Set(uid, text)
	}
	view := joinView(py.Dict(candidate), after)

	closed := slices.Concat(a.Lists("closed")...)
	var targets [][2]string
	if !manual {
		targets = newPRURLs(current, view)
	} else {
		task := taskByID(view, a.S("task"))
		if task == nil || !slices.Contains(prURLs(task), a.S("url")) {
			return 0, fail("%s is not a pr artifact of task %s in the candidate", a.S("url"), a.S("task"))
		}
		targets = [][2]string{{a.S("task"), a.S("url")}}
		if len(a.Lists("closed")) > 0 && len(closed) == 0 { // a bare --closed means this PR
			closed = []string{a.S("url")}
		}
	}
	added := []any{}
	for _, target := range targets {
		task := taskByID(view, target[0])
		actions, err := followUpActions(view, target[0], target[1], rules, now, slices.Contains(closed, target[1]))
		if err != nil {
			return 0, err
		}
		task.Set("user_actions", append(slices.Clone(task.L("user_actions")), actions...))
		var uaOps []any
		for _, action := range objects(actions) {
			uaOps = append(uaOps, uaAddOp(target[0], action))
			added = append(added, action.Copy("task_id", target[0]))
		}
		addOps(ops, task.At("uid"), uaOps)
	}
	if len(added) > 0 || !py.Equal(ops, rawOps) {
		if err := writeAtomic(notesPath, jsonIndent(ops)+"\n"); err != nil {
			return 0, err
		}
	}
	printJSON(added)
	return 0, nil
}
