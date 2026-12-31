package supervisor

import (
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"slices"
	"strings"
	"syscall"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// execProgram replaces this process by argv, run in dir. Tests replace it.
var execProgram = func(dir string, argv []string) error {
	if err := os.Chdir(dir); err != nil {
		return err
	}
	path, err := findProgram(argv[0])
	if err != nil {
		return err
	}
	return syscall.Exec(path, argv, os.Environ())
}

// findProgram looks argv[0] up as execvp does, with its errors.
func findProgram(name string) (string, error) {
	path, err := exec.LookPath(name)
	switch {
	case err == nil:
		return path, nil
	case errors.Is(err, fs.ErrPermission):
		return "", syscall.EACCES
	}
	return "", syscall.ENOENT
}

// sessionCWD is where Claude runs: a git worker in its worktree, a non-git worker in its directory.
func sessionCWD(worker *Obj) any {
	if worker.S("kind") == "git" {
		return worker.V("worktree_path")
	}
	return worker.V("cwd")
}

// herdrTarget finds the session of a worker id or a manager handle p-NNNN.
func herdrTarget(state *Obj, ident string) (kind string, session *Obj, cwd any, label string, err error) {
	if w := firstWith(objectsAt(state, "workers"), "id", ident); w != nil {
		return "worker", w, sessionCWD(w), "task=" + py.Str(w.V("task_id")), nil
	}
	if p := projectByHandle(state, ident); p != nil {
		return "manager", orEmpty(p.V("manager")), p.V("dir"), "project=" + py.Str(p.V("id")), nil
	}
	return "", nil, nil, "", fail("%s is neither a worker id nor a manager handle (p-NNNN)", ident)
}

func projectByHandle(state *Obj, handle string) *Obj {
	for _, p := range objects(projects(state)) {
		if managerHandle(p) == handle {
			return p
		}
	}
	return nil
}

// figuresDir is the only folder outside its cwd a worker writes: the images it reports in `figures`
// (references/state-change-details.md, Figures).
func figuresDir(dir, workerID string) string {
	return py.Join(py.Join(py.Join(py.AbsPath(dir), ".supervisor"), "figures"), workerID)
}

// missingDoneCriteria are the lines of a task note's `## 完了条件` body that the prompt does not contain (each compared
// without its surrounding whitespace; blank lines are skipped).
func missingDoneCriteria(doneWhen any, prompt string) []string {
	missing := []string{}
	if !py.Truthy(doneWhen) {
		return missing
	}
	for _, line := range strings.Split(doneWhen.(string), "\n") {
		if line = py.Strip(line); line != "" && !strings.Contains(prompt, line) {
			missing = append(missing, line)
		}
	}
	return missing
}

func indented(lines []string) []string {
	out := make([]string, len(lines))
	for i, line := range lines {
		out[i] = "  " + line
	}
	return out
}

// launchBrief is what a launch is checked against besides the prompt.
type launchBrief struct {
	doneWhen any    // the body of `## 完了条件` of the worker's task note; every line of it must be in the prompt
	related  *Obj   // {section: body} of the related sections of the note; every line of them must be in the prompt
	prefix   string // the name_prefix of the terminal names (the terminal is prefix + ident)
	advisor  bool   // whether `## Locations` sets advisor; a manager's prompt must then name the terminal of sv-advisor
}

// launchArgv is the `hc run` argv that starts the herdr worker or manager ident. herdr: parsed `## Herdr` values. parent:
// the terminal address to start it under instead of `sv` (a project worker under its manager, projectWorkerParent), or nil.
// figures: a worker's figuresDir, passed with `--add-dir` so that it writes there without a permission prompt, or "".
func launchArgv(state *Obj, ident, prompt string, herdr *Obj, parent any, figures string, b launchBrief) ([]string, error) {
	kind, session, cwd, label, err := herdrTarget(state, ident)
	if err != nil {
		return nil, err
	}
	if b.advisor && kind == "manager" && !strings.Contains(prompt, "`"+b.prefix+"sv-advisor`") {
		return nil, fail("the prompt of %s does not name the advisor `%ssv-advisor`; fill the {advisor configured only: ...} block "+
			"(references/manager-prompt.md) and run launch-plan again", ident, b.prefix)
	}
	if err := checkRelated(ident, prompt, b.related); err != nil {
		return nil, err
	}
	if err := checkManagerHold(state, ident); err != nil {
		return nil, err
	}
	if session.S("runtime") != "herdr" || session.S("handle") != ident {
		return nil, fail("%s must have runtime 'herdr' and handle %s in the state before launch", ident, py.Repr(ident))
	}
	sid := session.S("session_id")
	if uuidRE.Match(sid) == nil {
		return nil, fail("%s has no uuid session_id: set a uuid4 in the candidate and commit it before launch", ident)
	}
	dir, _ := cwd.(string)
	if !strings.HasPrefix(dir, "/") {
		where := "cwd"
		if session.S("kind") == "git" {
			where = "worktree_path (run prepare-worktree first)"
		}
		return nil, fail("%s has no absolute %s", ident, where)
	}
	if py.Strip(prompt) == "" {
		return nil, fail("the prompt is empty")
	}
	if kind == "worker" {
		limit := any(defaultMaxWorkers)
		if herdr.Has("max_workers") {
			limit = herdr.V("max_workers")
		}
		var running []string
		for _, id := range runningWorkers(state) {
			if !py.Equal(id, ident) {
				running = append(running, py.Str(id))
			}
		}
		if n, _ := py.ToInt(limit); len(running) >= n {
			return nil, fail("max_workers %s reached (%s); start %s after one finishes", py.Str(limit), strings.Join(running, ", "), ident)
		}
		if err := checkWorkerStart(state, ident, session, prompt, b.doneWhen); err != nil {
			return nil, err
		}
	}
	argv := []string{"hc", "run", "--bg", "--json", "--name", b.prefix + ident, "--cwd", dir, "--label", "sv=" + kind, "--label", label,
		"--outlive-parent"}
	if py.Truthy(parent) {
		// Shown under its manager in Herdr; hc's own blocked / exit notes would go to the manager's input box, so they are off
		// and sv-watch forwards those changes to sv (its parent is not sv).
		argv = append(argv, "--parent", py.Str(parent), "--no-notify")
	}
	argv = append(argv, workerPath(herdr)...)
	argv = append(argv, "claude", "--session-id", sid)
	if kind == "worker" && figures != "" {
		argv = append(argv, "--add-dir", figures)
	}
	argv = append(argv, modelOption(session)...)
	// The prompt goes last: a variadic option right before it would take it as a value.
	return append(argv, "--permission-mode", "auto", "-n", titleOr(session, ident), reportToolHead+b.prefix+reportToolTail, prompt), nil
}

func workerPath(herdr *Obj) []string {
	if path := herdr.S("worker_path"); path != "" {
		return []string{"env", "PATH=" + path}
	}
	return nil
}

func modelOption(session *Obj) []string {
	if py.Truthy(session.V("model")) {
		return []string{"--model", py.Str(session.V("model"))}
	}
	return nil
}

func titleOr(session *Obj, ident string) string { return py.Str(py.Or(session.V("title"), ident)) }

func checkManagerHold(state *Obj, ident string) error {
	for _, p := range objects(projects(state)) {
		if managerHandle(p) == ident && held(p) {
			return fail("the project of %s is on hold; its manager is not started", ident)
		}
	}
	return nil
}

func checkRelated(ident, prompt string, related *Obj) error {
	if related == nil {
		return nil
	}
	for _, name := range related.Keys() {
		if missing := missingDoneCriteria(related.V(name), prompt); len(missing) > 0 {
			return failLines(append([]string{"the prompt of " + ident + " lacks these lines of `## " + name + "` of its note; put the section's body " +
				"under the related context block (references/worker-prompt.md, manager-prompt.md) and run launch-plan again:"}, indented(missing)...))
		}
	}
	return nil
}

// checkWorkerStart has the serial queue and `## 完了条件` checks of a worker start, whatever its runtime.
func checkWorkerStart(state *Obj, ident string, session *Obj, prompt string, doneWhen any) error {
	taskID := session.V("task_id")
	for _, t := range objectsAt(state, "tasks") {
		if !py.Equal(t.V("id"), taskID) || !py.Truthy(t.V("after")) {
			continue
		}
		serial, err := serialStatus(state, py.Str(taskID), nil)
		if err != nil {
			return err
		}
		if !py.Truthy(serial.At("ready")) {
			waiting := py.Str(serial.At("waiting_for"))
			return fail("%s runs after %s (serial queue); start %s once %s has finished its work", py.Str(taskID), waiting, ident, waiting)
		}
		break
	}
	if missing := missingDoneCriteria(doneWhen, prompt); len(missing) > 0 {
		return failLines(append([]string{"the prompt of " + ident + " lacks these lines of `## 完了条件` of the " + py.Str(taskID) + " note; put the " +
			`section's body under "Done when:" (references/worker-prompt.md) and run launch-plan again:`}, indented(missing)...))
	}
	return nil
}

// cloudLaunchArgv is the argv that creates the cloud session of worker ident (references/cloud-workers.md), run in its
// worktree. cloud: parsed `## Cloud` values; the prompt must name their mailbox, where the worker writes its reports.
func cloudLaunchArgv(state *Obj, ident, prompt string, cloud *Obj, doneWhen any, related *Obj) ([]string, error) {
	kind, session, cwd, _, err := herdrTarget(state, ident)
	if err != nil {
		return nil, err
	}
	if kind != "worker" || session.S("runtime") != "cloud" || session.S("handle") != ident {
		return nil, fail("%s must be a worker with runtime 'cloud' and handle %s in the state before launch", ident, py.Repr(ident))
	}
	if sid := session.V("session_id"); sid != nil {
		return nil, fail("%s already has the cloud session %s; send it a message with cloud-send", ident, py.Str(sid))
	}
	if dir, _ := cwd.(string); session.S("kind") != "git" || !strings.HasPrefix(dir, "/") {
		return nil, fail("%s has no absolute worktree_path (run prepare-worktree first)", ident)
	}
	mailbox := cloud.S("mailbox")
	if mailbox == "" {
		return nil, fail("`## Cloud` of CLAUDE.md has no mailbox (references/cloud-workers.md, Setup)")
	}
	if !strings.Contains(prompt, mailbox) {
		return nil, fail("the prompt of %s does not name the mailbox %s; fill the cloud brief (references/cloud-workers.md) and run "+
			"launch-plan again", ident, mailbox)
	}
	if err := checkRelated(ident, prompt, related); err != nil {
		return nil, err
	}
	if err := checkWorkerStart(state, ident, session, prompt, doneWhen); err != nil {
		return nil, err
	}
	// --cloud takes the prompt as its value; auto mode keeps the session from stopping at a prompt for its mailbox write.
	argv := []string{"claude", "--cloud", prompt, "-n", titleOr(session, ident), "--permission-mode", "auto"}
	return append(argv, modelOption(session)...), nil
}

func cloudSendArgv(state *Obj, ident, message string) ([]string, error) {
	_, session, _, _, err := herdrTarget(state, ident)
	if err != nil {
		return nil, err
	}
	sid := session.S("session_id")
	if session.S("runtime") != "cloud" || cloudSessionRE.Match(sid) == nil {
		return nil, fail("%s is not a cloud worker with a session_id", ident)
	}
	if py.Strip(message) == "" {
		return nil, fail("the message is empty")
	}
	return []string{"claude", "-p", "--cloud", sid, "--output-format", "json"}, nil
}

// sendArgv is the command that sends message to the session of a worker or manager; a cloud session reads it on stdin.
func sendArgv(state *Obj, ident, message, prefix string) ([]string, error) {
	_, session, _, _, err := herdrTarget(state, ident)
	switch {
	case err != nil:
		return nil, err
	case session.S("runtime") == "cloud":
		return cloudSendArgv(state, ident, message)
	case session.S("runtime") != "herdr" || !py.Truthy(session.V("handle")):
		return nil, fail("%s has no session to send to", ident)
	case py.Strip(message) == "":
		return nil, fail("the message is empty")
	}
	// After "--", so that a message starting with "-" is never read as an option.
	return []string{"hc", "send", prefix + py.Str(session.V("handle")), "--", strings.TrimRight(message, "\n")}, nil
}

// resumeCommand is the directory and argv of the program that resumes the conversation of the herdr manager ident, without
// a prompt: after a Herdr restart its kept terminal holds only a shell (`hc keep`), and `svctl session` runs this in that shell
// (launch-plan --resume --exec) so that the terminal keeps its address and the workers started under it stay its children.
func resumeCommand(state *Obj, ident string, herdr *Obj, prefix string) (dir string, argv []string, err error) {
	argv, err = resumeArgv(state, ident, herdr, prefix)
	if err != nil {
		return "", nil, err
	}
	_, _, cwd, _, _ := herdrTarget(state, ident)
	return cwd.(string), argv[slices.Index(argv, "--parent")+2:], nil
}

// resumeArgv is the `hc run` argv that resumes the conversation of the herdr manager ident in a new terminal under `sv`:
// `svctl session`'s fallback when it cannot resume it in its own terminal (resumeCommand).
func resumeArgv(state *Obj, ident string, herdr *Obj, prefix string) ([]string, error) {
	kind, session, cwd, label, err := herdrTarget(state, ident)
	if err != nil {
		return nil, err
	}
	sid := session.S("session_id")
	if kind != "manager" || session.S("runtime") != "herdr" || uuidRE.Match(sid) == nil {
		return nil, fail("%s is not a herdr manager with a uuid session_id", ident)
	}
	if session.S("intended_state") == "terminated" {
		return nil, fail("%s is intended terminated; it is not resumed", ident)
	}
	if err := checkManagerHold(state, ident); err != nil {
		return nil, err
	}
	dir, _ := cwd.(string)
	if !strings.HasPrefix(dir, "/") {
		return nil, fail("%s has no absolute cwd", ident)
	}
	argv := []string{"hc", "run", "--bg", "--json", "--name", prefix + ident, "--cwd", dir, "--label", "sv=" + kind, "--label", label,
		"--outlive-parent", "--parent", prefix + "sv"}
	argv = append(argv, workerPath(herdr)...)
	argv = append(argv, "claude", "--resume", sid)
	argv = append(argv, modelOption(session)...)
	return append(argv, "--permission-mode", "auto", "-n", titleOr(session, ident), reportToolHead+prefix+reportToolTail), nil
}

// projectWorkerParent is the address of the live manager terminal of the project of worker ident, or nil (not a project
// worker, or the manager is not live: the worker then starts under `sv`).
func projectWorkerParent(state *Obj, ident string, run runner, prefix string) (any, error) {
	worker := firstWith(objectsAt(state, "workers"), "id", ident)
	if worker == nil {
		return nil, nil
	}
	task := firstWith(objectsAt(state, "tasks"), "id", worker.V("task_id"))
	if !py.Truthy(task.V("project_id")) {
		return nil, nil
	}
	project := firstWith(objects(projects(state)), "id", task.V("project_id"))
	if project == nil {
		project = py.Obj("id", task.V("project_id"))
	}
	value, err := hcJSONWith(run, "hc", "get", prefix+managerHandle(project), "--json")
	if stateValueOrOS(err) {
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	got := py.Dict(value)
	if got.S("state") == "live" {
		return got.V("address"), nil
	}
	return nil, nil
}

// briefNoteSections are the sections of the note a launch brief of ident is checked against: its task's note for a worker,
// the project note for a manager; none without a uid or a note in the vault.
func briefNoteSections(statePath string, state *Obj, ident string) (*Obj, error) {
	var item *Obj
	if worker := firstWith(objectsAt(state, "workers"), "id", ident); worker != nil {
		item = firstWith(objectsAt(state, "tasks"), "id", worker.V("task_id"))
	} else {
		item = projectByHandle(state, ident)
	}
	if !py.Truthy(item.V("uid")) {
		return py.NewObject(), nil
	}
	_, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		return nil, err
	}
	paths := uids.L(item.S("uid"))
	if paths == nil {
		return py.NewObject(), nil
	}
	_, body, _ := parseFrontmatter(texts.S(py.Str(paths[0])))
	return parseSections(body), nil
}
