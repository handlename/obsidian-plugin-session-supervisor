package supervisor

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// The first line of a Review request to a manager (references/manager-prompt.md).
var reviewRequestRE = py.Compile(`\s*From the supervisor: Review request (R-\d{4,}) for worker (w-\d{4,})`)

func readTextArg(path string) (string, error) {
	if path != "-" {
		return py.ReadText(path)
	}
	data, err := io.ReadAll(Stdin)
	return py.Newlines.Replace(string(data)), err
}

func cmdParseProjectReport(a args.Values) (int, error) {
	text, err := readTextArg(a.S("file"))
	if err != nil {
		return 0, err
	}
	result := parseProjectReport(text, a.V("expect-project"))
	printJSON(result)
	if result.V("ok") != true {
		return 1, nil
	}
	return 0, nil
}

func cmdPlanActions(a args.Values) (int, error) {
	text, err := readTextArg(a.S("file"))
	if err != nil {
		return 0, err
	}
	result := parseProjectReport(text, a.V("project"))
	if result.V("ok") != true {
		return 0, fail("%s", py.Str(result.V("error")))
	}
	view, err := loadView(a.S("state"), true)
	if err != nil {
		return 0, err
	}
	project, err := projectOf(view, a.S("project"))
	if err != nil {
		return 0, err
	}
	var titles []any
	if uid := project.V("uid"); py.Truthy(uid) {
		_, texts, _, err := vaultIndex(a.S("state"))
		if err != nil {
			return 0, err
		}
		titles = proposalTitles(texts, py.Str(uid))
	}
	actions, err := planActions(view, a.S("project"), result.O("report"), py.List(a.List("running")), titles)
	if err != nil {
		return 0, err
	}
	printJSON(actions)
	return 0, nil
}

func cmdRoster(a args.Values) (int, error) {
	view, err := loadView(a.S("state"), true)
	if err != nil {
		return 0, err
	}
	prefix, err := dirNamePrefix(supervisorDir(a.S("state")))
	if err != nil {
		return 0, err
	}
	text, err := roster(view, a.S("project"), prefix)
	fmt.Fprint(Stdout, text)
	return 0, err
}

func cmdWaits(a args.Values) (int, error) {
	view, err := loadView(a.S("state"), true)
	if err != nil {
		return 0, err
	}
	now := a.S("now")
	if now == "" {
		now = nowText()
	}
	found, err := waits(view, now, a.Int("hub-minutes"), a.Int("review-minutes"), nil, managersResumedAt(a.S("state")))
	if err != nil {
		return 0, err
	}
	printJSON(found)
	return 0, nil
}

// hcListing is `hc ls --all --json`, or the file at from that holds its output.
func hcListing(from string) (any, error) {
	if from != "" {
		return readJSON(from)
	}
	return hcJSON("hc", "ls", "--all", "--json")
}

// listedTerminals are the terminals of hcListing as the supervisor of a state sees them, with its name_prefix.
func listedTerminals(a args.Values) (terminals []any, prefix string, err error) {
	data, err := hcListing(a.S("from"))
	if err != nil {
		return nil, "", err
	}
	if prefix, err = dirNamePrefix(supervisorDir(a.S("state"))); err != nil {
		return nil, "", err
	}
	return terminalsOf(data, prefix), prefix, nil
}

func cmdVanishedManagers(a args.Values) (int, error) {
	state, err := readStateV3(a.S("state"))
	if err != nil {
		return 0, err
	}
	terminals, _, err := listedTerminals(a)
	if err != nil {
		return 0, err
	}
	for _, handle := range vanishedManagers(state, terminals) {
		fmt.Fprintln(Stdout, handle)
	}
	return 0, nil
}

func cmdManagerReconcile(a args.Values) (code int, err error) {
	defer catchState(&err)
	view, err := loadView(a.S("state"), true)
	if err != nil {
		return 0, err
	}
	project, err := projectOf(view, a.S("project"))
	if err != nil {
		return 0, err
	}
	terminals, _, err := listedTerminals(a)
	if err != nil {
		return 0, err
	}
	manager, handle := py.Dict(project.At("manager")), managerHandle(project)
	rows := managerRowsFromHC(manager, handle, terminals, herdrHandles(view))
	ref := any(a.S("last-message-ref"))
	if ref == "" {
		ref = refReader(view, nil)(handle)
	}
	events := py.Obj("last_message_ref", ref, "pending_approval", anyBlocked(rows))
	printJSON(managerReconcile(manager, rows, events, nowText(), held(project)))
	return 0, nil
}

func cmdObserveHc(a args.Values) (int, error) {
	state, err := readStateV3(a.S("state"))
	if err != nil {
		return 0, err
	}
	terminals, prefix, err := listedTerminals(a)
	if err != nil {
		return 0, err
	}
	printJSON(observeHC(state, terminals, prefix))
	return 0, nil
}

func cmdLastMessage(a args.Values) (int, error) {
	state, err := readStateV3(a.S("state"))
	if err != nil {
		return 0, err
	}
	_, session, cwd, _, err := herdrTarget(state, a.S("id"))
	if err != nil {
		return 0, err
	}
	sid := session.S("session_id")
	if session.S("runtime") != "herdr" || uuidRE.Match(sid) == nil {
		return 0, fail("%s is not a herdr session with a uuid session_id", a.S("id"))
	}
	dir, _ := cwd.(string)
	path, err := transcriptPath(dir, sid)
	if err != nil {
		return 0, err
	}
	text, err := py.ReadText(path)
	if err != nil {
		return 0, err
	}
	found := lastAssistantMessage(strings.Split(text, "\n"))
	if found == nil {
		return 0, fail("%s has no assistant message with text yet", path)
	}
	if err := writeAtomic(a.S("out"), found.S("text")); err != nil {
		return 0, err
	}
	printJSON(py.Obj("message_ref", found.V("message_ref"), "path", path))
	return 0, nil
}

func cmdTurnStart(a args.Values) (code int, err error) {
	defer catchState(&err)
	statePath := a.S("state")
	state, err := readStateV3(statePath)
	if err != nil {
		return 0, err
	}
	dir := supervisorDir(statePath)
	prefix, err := dirNamePrefix(dir)
	if err != nil {
		return 0, err
	}
	warnings := []any{}
	terminals, err := waitAndList(state, a.List("wait"), prefix)
	if err != nil {
		if !stateValueOrOS(err) {
			return 0, err
		}
		terminals, warnings = nil, append(warnings, "the sessions could not be listed: "+errorText(err))
	}
	notes, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		return 0, err
	}
	view := joinView(state, notesByUID(texts, uids))
	scan, err := notesScan(state, texts, uids, notes)
	if err != nil {
		return 0, err
	}
	entries, problems, err := pendingChat(statePath)
	if err != nil {
		return 0, err
	}
	out := turnStart(view, scan, []any{entries, py.List(problems)}, terminals, refReader(state, nil), nowText(), prefix, managersResumedAt(statePath))
	vault, _, _, err := vaultLocations(dir)
	if err != nil {
		return 0, err
	}
	extracted := purePath(py.Join(py.Join(vault, py.Dir(pluginData)), "skill/scripts/state_tool.py"))
	// Only a tool that setup installed can be older than the extracted skill.
	if SkillDir != "" && py.IsFile(extracted) {
		theirs, err := os.ReadFile(extracted)
		if err != nil {
			return 0, err
		}
		ours, err := os.ReadFile(py.Join(SkillDir, "scripts/state_tool.py"))
		if err == nil && !bytes.Equal(theirs, ours) {
			warnings = append(warnings, "the installed state_tool.py differs from the extracted skill ("+extracted+"): do step 5 of the Capability check")
		}
	}
	if len(warnings) > 0 {
		out.Set("warnings", append(slices.Clone(out.L("warnings")), warnings...))
	}
	printJSON(out)
	return 0, nil
}

// waitAndList waits until the sessions whose signal started the turn stop working, and lists the terminals.
func waitAndList(state *Obj, waitFor []string, prefix string) ([]any, error) {
	waited := map[string]bool{}
	for _, s := range herdrSessions(state) {
		handle, ok := s.handle.(string)
		if !ok || waited[handle] || !slices.Contains(waitFor, handle) {
			continue
		}
		waited[handle] = true
		if _, err := run1("hc", "wait", prefix+handle, "--timeout", "60"); err != nil {
			return nil, err
		}
	}
	data, err := hcJSON("hc", "ls", "--all", "--json")
	if err != nil {
		return nil, err
	}
	return terminalsOf(data, prefix), nil
}

func cloudConfig(text string) (*Obj, error) {
	cloud, problems := parseCloud(text)
	if len(problems) > 0 {
		return nil, failLines(problems)
	}
	return cloud, nil
}

func isCloudWorker(state *Obj, ident string) bool {
	return slices.ContainsFunc(objectsAt(state, "workers"), func(w *Obj) bool { return w.S("id") == ident && w.S("runtime") == "cloud" })
}

func checkReportFormat(state *Obj, ident, prompt, fix string) error {
	if firstWith(objectsAt(state, "workers"), "id", ident) != nil && !strings.Contains(prompt, "```supervisor-report") {
		return fail("the prompt of %s lacks the standing rules with the report format; %s", ident, fix)
	}
	return nil
}

func relatedOf(sections *Obj) *Obj {
	related := py.NewObject()
	for _, name := range relatedSections {
		if sections.Has(name) {
			related.Set(name, sections.V(name))
		}
	}
	return related
}

// startHere runs a launch in this process, so that the prompt never becomes Bash text, which the guard would scan for
// blocked commands.
func startHere(argv []string) (int, error) {
	done, err := Run(Command{Argv: argv, Inherit: true})
	return done.Code, err
}

func cmdLaunchPlan(a args.Values) (int, error) {
	statePath, ident := a.S("state"), a.S("worker")
	state, err := readStateV3(statePath)
	if err != nil {
		return 0, err
	}
	text, err := claudeMDText(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	if isCloudWorker(state, ident) && !a.Flag("resume") {
		cloud, err := cloudConfig(text)
		if err != nil {
			return 0, err
		}
		return launchCloud(a, state, cloud)
	}
	herdr, problems := parseHerdr(text)
	if len(problems) > 0 {
		return 0, failLines(problems)
	}
	prefix, err := namePrefix(text)
	if err != nil {
		return 0, err
	}
	if a.Flag("resume") {
		return launchResume(a, state, herdr, prefix)
	}
	if a.S("prompt-file") == "" {
		return 0, fail("--prompt-file is required without --resume")
	}
	prompt, err := py.ReadText(a.S("prompt-file"))
	if err != nil {
		return 0, err
	}
	if a.Flag("rules") {
		rules, err := workerRules(state, statePath, ident, prefix)
		if err != nil {
			return 0, err
		}
		prompt = strings.TrimRight(prompt, "\n") + "\n\n" + rules
	}
	if err := checkReportFormat(state, ident, prompt, "run launch-plan again with --rules, which adds them"); err != nil {
		return 0, err
	}
	figures := figuresDir(supervisorDir(statePath), ident)
	sections, err := briefNoteSections(statePath, state, ident)
	if err != nil {
		return 0, err
	}
	parent, err := projectWorkerParent(state, ident, run1, prefix)
	if err != nil {
		return 0, err
	}
	locations, _ := parseLocations(text)
	_, advisor := locations[advisorKey]
	argv, err := launchArgv(state, ident, prompt, herdr, parent, figures, launchBrief{sections.V(doneWhenSection), relatedOf(sections), prefix, advisor})
	if err != nil {
		return 0, err
	}
	if a.Flag("run") {
		if slices.Contains(argv, "--add-dir") {
			if err := os.MkdirAll(figures, 0o777); err != nil {
				return 0, err
			}
		}
		return startHere(argv)
	}
	printJSON(py.Obj("argv", py.List(argv)))
	return 0, nil
}

func launchResume(a args.Values, state, herdr *Obj, prefix string) (int, error) {
	if a.Flag("exec") {
		dir, argv, err := resumeCommand(state, a.S("worker"), herdr, prefix)
		if err != nil {
			return 0, err
		}
		return 0, execProgram(dir, argv)
	}
	argv, err := resumeArgv(state, a.S("worker"), herdr, prefix)
	if err != nil {
		return 0, err
	}
	if a.Flag("run") {
		return startHere(argv)
	}
	printJSON(py.Obj("argv", py.List(argv)))
	return 0, nil
}

func launchCloud(a args.Values, state, cloud *Obj) (int, error) {
	statePath, ident := a.S("state"), a.S("worker")
	if a.S("prompt-file") == "" {
		return 0, fail("--prompt-file is required")
	}
	if a.Flag("rules") {
		return 0, fail("--rules is for a Herdr worker: a cloud worker's standing rules are changed by hand (references/cloud-workers.md, Brief)")
	}
	prompt, err := py.ReadText(a.S("prompt-file"))
	if err != nil {
		return 0, err
	}
	if err := checkReportFormat(state, ident, prompt, "add what worker-rules prints, changed as references/cloud-workers.md says"); err != nil {
		return 0, err
	}
	sections, err := briefNoteSections(statePath, state, ident)
	if err != nil {
		return 0, err
	}
	argv, err := cloudLaunchArgv(state, ident, prompt, cloud, sections.V(doneWhenSection), relatedOf(sections))
	if err != nil {
		return 0, err
	}
	_, _, cwd, _, _ := herdrTarget(state, ident)
	if !a.Flag("run") {
		printJSON(py.Obj("cwd", cwd, "argv", py.List(argv)))
		return 0, nil
	}
	code, output, err := runInPTY(argv, cwd.(string), cloudTimeout)
	if err != nil {
		return 0, err
	}
	created := parseCloudCreated(output)
	if created == nil {
		lines := []string{fmt.Sprintf("claude --cloud exited with %d without a session URL; its output:", code)}
		for _, line := range py.SplitLines(stripEscapes(output)) {
			if py.Strip(line) != "" {
				lines = append(lines, "  "+line)
			}
		}
		return 0, failLines(lines)
	}
	printJSON(created)
	return 0, nil
}

func cmdCloudSend(a args.Values) (int, error) {
	state, err := readStateV3(a.S("state"))
	if err != nil {
		return 0, err
	}
	message, err := py.ReadText(a.S("message-file"))
	if err != nil {
		return 0, err
	}
	argv, err := cloudSendArgv(state, a.S("worker"), message)
	if err != nil {
		return 0, err
	}
	return runSend(argv, message)
}

// checkReviewRequest refuses a Review request (references/manager-prompt.md) that lacks a line of `## 完了条件` of the
// worker's task note. doneWhenOf gives the body of that section by worker id, or nil. Any other message passes.
func checkReviewRequest(message string, doneWhenOf func(workerID string) (any, error)) error {
	m := reviewRequestRE.Match(message)
	if m == nil {
		return nil
	}
	for _, r := range message[m.End(0):] {
		if py.IsWord(r) {
			return nil // the worker id goes on: no word ends here
		}
		break
	}
	doneWhen, err := doneWhenOf(m.Group(2))
	if err != nil {
		return err
	}
	if missing := missingDoneCriteria(doneWhen, message); len(missing) > 0 {
		return failLines(append([]string{"the Review request " + m.Group(1) + " lacks these lines of `## 完了条件` of the task note of " + m.Group(2) +
			"; put the section's body into it (references/manager-prompt.md, Review request) and send it again:"}, indented(missing)...))
	}
	return nil
}

func cmdSend(a args.Values) (int, error) {
	state, err := readStateV3(a.S("state"))
	if err != nil {
		return 0, err
	}
	message, err := py.ReadText(a.S("message-file"))
	if err != nil {
		return 0, err
	}
	err = checkReviewRequest(message, func(workerID string) (any, error) {
		sections, err := briefNoteSections(a.S("state"), state, workerID)
		return sections.V(doneWhenSection), err
	})
	if err != nil {
		return 0, err
	}
	prefix, err := dirNamePrefix(supervisorDir(a.S("state")))
	if err != nil {
		return 0, err
	}
	argv, err := sendArgv(state, a.S("id"), message, prefix)
	if err != nil {
		return 0, err
	}
	return runSend(argv, message)
}

// runSend gives the message on stdin too, for a cloud session, so that a message starting with "-" is never read as an
// option; hc reads no stdin.
func runSend(argv []string, message string) (int, error) {
	done, err := Run(Command{Argv: argv, Input: &message})
	if err != nil {
		return 0, err
	}
	text := done.Stdout
	if text == "" {
		text = done.Stderr
	}
	fmt.Fprintln(Stdout, py.Strip(text))
	return done.Code, nil
}

func cmdWorkerRuntime(a args.Values) (int, error) {
	state, err := readStateV3(a.S("state"))
	if err != nil {
		return 0, err
	}
	text, err := claudeMDText(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	_, texts, uids, err := vaultIndex(a.S("state"))
	if err != nil {
		return 0, err
	}
	cloud, err := cloudConfig(text)
	if err != nil {
		return 0, err
	}
	found, err := workerRuntime(state, notesByUID(texts, uids), a.S("task"), cloud, a.V("cwd"), githubOrigin)
	if err != nil {
		return 0, err
	}
	printJSON(found)
	return 0, nil
}
