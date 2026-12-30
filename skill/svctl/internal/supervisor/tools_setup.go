package supervisor

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	supervisorModel = "opus"
	stateTool       = "state_tool.py"
	chatDir         = "chat"
	guardMatcher    = "Edit|MultiEdit|Write|NotebookEdit|Bash"
	miseShims       = "~/.local/share/mise/shims"
)

// supervisorSettings is for sv only, not for sv-chat. The claude.ai connectors (Slack, Notion, ...) are tools sv must not
// use, and their names alone fill its context; claude-artifacts, which holds the mailbox of cloud workers, is not one of
// them. Every call reads the whole context again, so sv compacts earlier than the default; the digest restores what it needs.
func supervisorSettings() *Obj {
	return py.Obj("model", supervisorModel, "disableClaudeAiConnectors", true, "autoCompactWindow", 300_000)
}

// reported is one line of what setup did: a status and the path, which may be followed by a remark.
type reported struct{ status, path string }

// hook is one that setup installs. earlier is the command that the setups before svctl wrote for it.
type hook struct{ event, matcher, command, earlier string }

func insideGit(path string) bool {
	for dir := locations.Real(path); ; dir = py.Dir(dir) {
		if py.Exists(py.Join(dir, ".git")) {
			return true
		}
		if dir == py.Dir(dir) {
			return false
		}
	}
}

func cmdSetup(a args.Values) (int, error) {
	if skill := a.S("skill"); skill != "" {
		SkillDir = py.AbsPath(py.ExpandUser(skill))
	}
	if SkillDir == "" {
		return 0, fail("--skill is missing; run setup with scripts/setup.sh of the skill")
	}
	target := py.AbsPath(py.ExpandUser(a.S("dir")))
	if insideGit(target) {
		return 0, fail("%s is inside a git repository; choose a directory outside any repository", target)
	}
	mdPath := py.Join(target, "CLAUDE.md")
	oldMD, hasMD, err := readIfExists(mdPath)
	if err != nil {
		return 0, err
	}
	newMD := claudeMD
	if hasMD {
		newMD = oldMD
	}
	if newMD, err = addMissingLocations(newMD, target); err != nil {
		return 0, err
	}
	shims := py.ExpandUser(miseShims)
	if !py.IsDir(shims) {
		shims = ""
	}
	if newMD, err = addMissingHerdr(newMD, os.Getenv("PATH"), shims); err != nil {
		return 0, err
	}
	var vaultReport []reported
	if a.S("vault") != "" {
		vault := py.ExpandUser(a.S("vault"))
		if !strings.HasPrefix(vault, "/") {
			return 0, fail("--vault must be an absolute path or start with ~, got %s", py.Repr(a.S("vault")))
		}
		values, _ := parseLocations(newMD)
		if current, ok := values["vault"]; !ok {
			if newMD, err = addSectionLines(newMD, locationsHeading, locationsNote, []string{"- vault: " + vault + "\n"}); err != nil {
				return 0, err
			}
		} else if locations.Real(current) != locations.Real(vault) {
			vaultReport = append(vaultReport, reported{"kept", fmt.Sprintf("vault %s (not %s; change it in CLAUDE.md)", current, vault)})
		}
	}
	settingsPath := py.Join(target, ".claude/settings.json")
	settings, err := readSettings(settingsPath, []string{"SessionStart", "PreToolUse"}, "setup")
	if err != nil {
		return 0, err
	}

	// Read again when it is written, but an error in it must come before the first change.
	if _, err := readSettings(py.Join(target, chatDir+"/.claude/settings.json"), []string{"PreToolUse"}, "setup"); err != nil {
		return 0, err
	}

	if err := makeDirs(py.Join(target, ".supervisor")); err != nil {
		return 0, err
	}
	script, svctl, statePath := py.Join(target, ".supervisor/"+stateTool), py.Join(target, ".supervisor/svctl"), py.Join(target, "state.json")
	var report []reported
	if a.S("skill") != "" {
		// Before the script that passes calls on to it. A failure up to here leaves the installed version in use.
		status, err := installSelf(svctl, target)
		if err != nil {
			return 0, err
		}
		report = append(report, reported{status, svctl})
	}
	status, err := installFile(py.Join(SkillDir, "scripts/"+stateTool), script)
	if err != nil {
		return 0, err
	}
	report = append(report, reported{status, script})
	wanted := []hook{digestHook(target), guardHook(target, target, "")}
	// A model the user already chose is kept; the Capability check (references/capability-check.md) reports a non-opus supervisor.
	if status, err = installHooks(settingsPath, settings, wanted, supervisorSettings()); err != nil {
		return 0, err
	}
	report = append(report, reported{status, settingsPath})

	if py.Exists(statePath) {
		report = append(report, reported{"exists", statePath})
	} else {
		if err := writeAtomic(statePath, serialize(emptyState(target))); err != nil {
			return 0, err
		}
		report = append(report, reported{"created", statePath})
	}

	// CLAUDE.md goes first: setupVault reads its vault, which --vault may have just added.
	mdReport := reported{"exists", mdPath}
	switch {
	case !hasMD:
		mdReport.status, err = "created", os.WriteFile(mdPath, []byte(newMD), 0o666)
	case newMD != oldMD:
		mdReport.status, err = "updated", writeAtomic(mdPath, newMD)
	}
	if err != nil {
		return 0, err
	}
	for _, step := range []func() ([]reported, error){
		func() ([]reported, error) { return setupVault(target) },
		func() ([]reported, error) { return setupChat(target) },
		func() ([]reported, error) { return setupLauncher(target) },
		func() ([]reported, error) {
			return installAsset("references/core-rules.md", py.Join(target, coreRules))
		},
		func() ([]reported, error) {
			return setupProjectHooks(target, func(h hook) hook { return h }), nil
		},
	} {
		done, err := step()
		if err != nil {
			return 0, err
		}
		report = append(report, done...)
	}
	for _, r := range slices.Concat(report, []reported{mdReport}, vaultReport) {
		fmt.Fprintf(Stdout, "%s: %s\n", r.status, r.path)
	}
	return 0, nil
}

// installSelf makes dest a copy of the running svctl and says what it did, as installFile does. The copy replaces the
// installed one only after it ran there and its guard, called like the hook calls it, blocked and passed what it should.
func installSelf(dest, dir string) (status string, err error) {
	data, err := os.ReadFile(Self)
	if err != nil {
		return "", err
	}
	status = "created"
	if info, err := os.Stat(dest); err == nil {
		status = "updated"
		if old, err := os.ReadFile(dest); err == nil && bytes.Equal(old, data) && info.Mode()&0o100 != 0 {
			return "exists", nil
		}
	}
	file, err := os.CreateTemp(py.Dir(dest), ".svctl-*")
	if err != nil {
		return "", err
	}
	tmp := file.Name()
	defer os.Remove(tmp)
	_, err = file.Write(data)
	if err = errors.Join(err, file.Chmod(0o755), file.Close()); err != nil {
		return "", err
	}
	if err := tryBinary(tmp, dir); err != nil {
		return "", fail("the new svctl does not work, and nothing was installed: %v", err)
	}
	// A running svctl keeps its file.
	return status, os.Rename(tmp, dest)
}

func tryBinary(binary, dir string) error {
	done, err := Run(Command{Argv: []string{binary, "version"}, NoInput: true, Timeout: time.Minute})
	if err != nil {
		return err
	}
	if got := strings.TrimSpace(done.Stdout); done.Code != 0 || got != SourceHash {
		return fmt.Errorf("version printed %q instead of %q", got, SourceHash)
	}
	hook := guardHookCommand(binary, dir, "")
	for _, try := range []struct {
		command string
		want    int
	}{{"git push", 2}, {"git log", 0}} {
		call := py.Encode(py.Obj("tool_name", "Bash", "tool_input", py.Obj("command", try.command), "cwd", dir), py.Default)
		done, err := Run(Command{Argv: []string{"/bin/sh", "-c", hook}, Input: &call, Timeout: time.Minute})
		if err != nil {
			return err
		}
		if done.Code != try.want {
			return fmt.Errorf("its guard ended with %d instead of %d for `%s`: %s", done.Code, try.want, try.command, done.Stderr)
		}
	}
	return nil
}

func readIfExists(path string) (text string, exists bool, err error) {
	if !py.Exists(path) {
		return "", false, nil
	}
	text, err = py.ReadText(path)
	return text, true, err
}

// setupProjectNotes brings the `## タスク` section of the open project notes up to date, like the dashboard: one the user
// edited is only reported. It holds the lock of commit, which writes the same notes.
func setupProjectNotes(dir string) ([]reported, error) {
	lock, err := os.Open(dir)
	if err != nil {
		return nil, err
	}
	defer lock.Close()
	for err = syscall.EINTR; err == syscall.EINTR; {
		err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX)
	}
	if err != nil {
		return nil, err
	}
	notes, texts, _, err := vaultIndex(py.Join(dir, "state.json"))
	if err != nil {
		return nil, err
	}
	var report []reported
	for _, rel := range texts.Keys() {
		text := texts.S(rel)
		props, body, problems := parseFrontmatter(text)
		if len(problems) > 0 || noteKind(props) != "project" || py.InStrings(props.V("status"), []string{"done", "archived"}) {
			continue
		}
		path := py.Join(notes, rel)
		if migrated := migratedProjectNote(text); migrated != text {
			if err := writeAtomic(path, migrated); err != nil {
				return nil, err
			}
			report = append(report, reported{"updated", path})
		} else if problem := outdatedKanbans(parseSections(body).S(tasksSection)); problem != "" {
			report = append(report, reported{"outdated", fmt.Sprintf("%s (## タスク: %s; references/maintenance.md)", path, problem)})
		}
	}
	return report, nil
}

// setupVault creates the dashboard note when it is missing, and replaces one that is exactly what an earlier version
// created. One the user edited is never written, only reported as outdated (outdatedKanbans). Templates are built with
// the user (references/setup.md, Vault interview); the commands and styles come from the Obsidian plugin.
func setupVault(dir string) ([]reported, error) {
	vault, dashboard, templates, err := vaultLocations(dir)
	if err != nil {
		return nil, err
	}
	_, root, _, err := notesRoot(dir)
	if err != nil {
		return nil, err
	}
	if root != "" {
		if err := makeDirs(py.Join(vault, root)); err != nil {
			return nil, err
		}
	}
	path, text := py.Join(vault, dashboard), dashboardText(templates, root, waitsShared)
	old, exists, err := readIfExists(path)
	if err != nil {
		return nil, err
	}
	report := reported{"exists", path}
	switch {
	case !exists:
		report.status = "created"
		if err = makeDirs(py.Dir(path)); err == nil {
			err = writeAtomic(path, text)
		}
	case old == dashboardText(templates, root, waitsOwn) || old == dashboardText(templates, root, waitsNone):
		report.status, err = "updated", writeAtomic(path, text)
	case outdatedKanbans(old) != "":
		report = reported{"outdated", fmt.Sprintf("%s (%s; references/maintenance.md)", path, outdatedKanbans(old))}
	}
	if err != nil {
		return nil, err
	}
	projectNotes, err := setupProjectNotes(dir)
	if err != nil {
		return nil, err
	}
	// Note templates are the user's: setup only reports those whose notes would differ from the ones commit creates.
	outdated, err := outdatedTemplates(py.Join(vault, templates))
	if err != nil {
		return nil, err
	}
	return slices.Concat([]reported{report}, projectNotes, outdated), nil
}

// setupChat prepares <dir>/chat, where the free-form session sv-chat runs: its guard (role chat) and its brief CLAUDE.md,
// which is overwritten when it differs, so that it stays in step with the chat subcommands.
func setupChat(dir string) ([]reported, error) {
	chat := py.Join(dir, chatDir)
	settingsPath := py.Join(chat, ".claude/settings.json")
	settings, err := readSettings(settingsPath, []string{"PreToolUse"}, "setup")
	if err != nil {
		return nil, err
	}
	status, err := installHooks(settingsPath, settings, []hook{guardHook(dir, chat, "chat")}, py.Obj("model", supervisorModel))
	if err != nil {
		return nil, err
	}
	brief, err := installAsset("assets/chat-CLAUDE.md", py.Join(chat, "CLAUDE.md"))
	return append([]reported{{status, settingsPath}}, brief...), err
}

// installAsset copies a file of the skill; one that is missing there is skipped.
func installAsset(name, dest string) ([]reported, error) {
	src := py.Join(SkillDir, name)
	if !py.Exists(src) {
		return []reported{{"skipped", dest}}, nil
	}
	status, err := installFile(src, dest)
	return []reported{{status, dest}}, err
}

// setupLauncher writes <dir>/sv.sh, the user's script that starts, restarts, and stops sv, sv-watch, and sv-chat. It is
// overwritten when it differs, like chat/CLAUDE.md, so that it keeps starting the sessions as this version expects.
func setupLauncher(dir string) ([]reported, error) {
	dest := py.Join(dir, "sv.sh")
	report, err := installAsset("assets/sv.sh", dest)
	if err != nil || report[0].status == "skipped" {
		return report, err
	}
	return report, os.Chmod(dest, 0o755)
}

func digestHook(dir string) hook {
	tool, digest := py.Join(dir, ".supervisor/"), " digest --state "+py.Quote(py.Join(dir, "state.json"))
	return hook{"SessionStart", "startup|resume|clear|compact", py.Quote(tool+"svctl") + digest, "python3 " + py.Quote(tool+stateTool) + digest}
}

// guardHook is the guard of the session that runs in dir and belongs to the supervisor directory sup.
func guardHook(sup, dir, role string) hook {
	earlier := "python3 " + py.Quote(py.Join(sup, ".supervisor/"+stateTool)) + guardArgs(dir, role) + "; [ $? -eq 3 ] && exit 2; exit 0"
	return hook{"PreToolUse", guardMatcher, guardHookCommand(py.Join(sup, ".supervisor/svctl"), dir, role), earlier}
}

func guardArgs(dir, role string) string {
	if role != "" {
		role = " --role " + role
	}
	return " guard --dir " + py.Quote(dir) + role
}

// guardHookCommand lets a call through only on the exit code that means "allowed", and Claude Code blocks it on 2. So a
// guard that is missing, cannot run, or crashes stops everything it covers (ADR 45). What the shell or svctl printed
// before the last line names the cause.
func guardHookCommand(svctl, dir, role string) string {
	return py.Quote(svctl) + guardArgs(dir, role) + " --hook; code=$?; [ $code -eq 10 ] && exit 0; [ $code -eq 3 ] && exit 2; " +
		`echo "[session-supervisor guard] blocked: svctl, which checks every edit and command, did not work (exit code $code; ` +
		`the cause is above), so all of them are stopped. Only the user can repair this, with Run setup in the settings of the ` +
		`Obsidian plugin Session Supervisor. Tell the user, and do not work around it." >&2; exit 2`
}

// setupProjectHooks brings the guards of the open projects up to date, as prepare-dir --project does for one. What it
// cannot update it reports, and goes on.
func setupProjectHooks(dir string, change func(hook) hook) []reported {
	statePath := py.Join(dir, "state.json")
	failed := func(path string, problem any) reported {
		return reported{"NOT UPDATED", fmt.Sprintf("%s (%v)", path, problem)}
	}
	// Of any schema version: a state that has yet to be migrated has projects too.
	value, err := readJSON(statePath)
	state, ok := value.(*Obj)
	if err != nil {
		return []reported{failed("the guards of the projects", "cannot read "+statePath+": "+errorText(err))}
	} else if !ok {
		return []reported{failed("the guards of the projects", statePath+" holds no object")}
	}
	var report []reported
	for _, project := range objects(state.L("projects")) {
		dest := project.S("dir")
		if dest == "" || truthyAt(project, "close") {
			continue
		}
		path := py.Join(dest, ".claude/settings.json")
		if !py.IsDir(dest) {
			report = append(report, failed(path, "the directory of "+project.S("id")+" is missing"))
			continue
		}
		settings, err := readSettings(path, []string{"PreToolUse"}, "setup")
		status := ""
		if err == nil {
			status, err = installHooks(path, settings, []hook{change(guardHook(dir, dest, "manager"))}, py.NewObject())
		}
		if err != nil {
			report = append(report, failed(path, errorText(err)))
			continue
		}
		report = append(report, reported{status, path})
	}
	return report
}

// cmdRestoreHooks puts the hooks of the Python version back in the place of the ones of svctl, on the way back to that
// version (references/setup.md). Its setup adds them beside, and does not know the ones of the projects.
func cmdRestoreHooks(a args.Values) (int, error) {
	dir := py.AbsPath(py.ExpandUser(a.S("dir")))
	script := py.Join(dir, ".supervisor/"+stateTool)
	done, err := Run(Command{Argv: []string{"python3", script, "version"}, NoInput: true, Timeout: time.Minute})
	if err != nil {
		return 0, err
	}
	if version := strings.TrimSpace(done.Stdout); done.Code != 0 || version == "" || version == SourceHash {
		return 0, fail("%s is not the one of the Python version; run the setup of the earlier plugin version first", script)
	}
	back := func(h hook) hook { h.command, h.earlier = h.earlier, h.command; return h }
	var report []reported
	chat := py.Join(dir, chatDir)
	for _, folder := range []struct {
		path  string
		hooks []hook
	}{{dir, []hook{back(digestHook(dir)), back(guardHook(dir, dir, ""))}}, {chat, []hook{back(guardHook(dir, chat, "chat"))}}} {
		path := py.Join(folder.path, ".claude/settings.json")
		settings, err := readSettings(path, []string{"SessionStart", "PreToolUse"}, "restore-hooks")
		if err != nil {
			return 0, err
		}
		status, err := installHooks(path, settings, folder.hooks, py.NewObject())
		if err != nil {
			return 0, err
		}
		report = append(report, reported{status, path})
	}
	code := 0
	for _, r := range append(report, setupProjectHooks(dir, back)...) {
		if r.status == "NOT UPDATED" {
			code = 1
		}
		fmt.Fprintf(Stdout, "%s: %s\n", r.status, r.path)
	}
	return code, nil
}

func readSettings(path string, events []string, rerun string) (*Obj, error) {
	text, exists, err := readIfExists(path)
	if err != nil {
		return nil, err
	}
	if !exists {
		return py.NewObject(), nil
	}
	value, err := py.Decode(text)
	var bad *py.JSONError
	if errors.As(err, &bad) {
		return nil, fail("%s is not valid JSON (%s); fix it and rerun %s", path, bad.Message, rerun)
	} else if err != nil {
		return nil, err
	}
	settings, ok := value.(*Obj)
	if !ok {
		return nil, fail("%s must contain a JSON object", path)
	}
	hooks, present := settings.Get("hooks")
	if !present {
		hooks = py.NewObject()
	}
	for _, event := range events {
		if !hookEntriesOK(hooks, event) {
			return nil, fail("%s: hooks.%s must be a list of hook entries; fix it and rerun %s", path, event, rerun)
		}
	}
	return settings, nil
}

func hookEntriesOK(hooks any, event string) bool {
	byEvent, ok := hooks.(*Obj)
	if !ok {
		return false
	}
	if !byEvent.Has(event) {
		return true
	}
	entries, ok := byEvent.V(event).([]any)
	return ok && !slices.ContainsFunc(entries, func(e any) bool {
		entry, ok := e.(*Obj)
		if !ok {
			return true
		}
		if !entry.Has("hooks") {
			return false
		}
		list, ok := entry.V("hooks").([]any)
		return !ok || slices.ContainsFunc(list, func(h any) bool { _, ok := h.(*Obj); return !ok })
	})
}

// installHooks adds each missing hook and each missing default key, keeping existing entries. A hook that is exactly the
// earlier command of a wanted one gets the wanted command, or goes when that is there too. It returns created, updated or
// exists.
func installHooks(path string, settings *Obj, wanted []hook, defaults *Obj) (string, error) {
	changed := false
	for _, w := range wanted {
		if !settings.Has("hooks") {
			settings.Set("hooks", py.NewObject())
		}
		hooks := settings.O("hooks")
		has := func(command string) bool {
			return slices.ContainsFunc(objects(hooks.L(w.event)), func(e *Obj) bool {
				return slices.ContainsFunc(objects(e.L("hooks")), func(h *Obj) bool { return h.S("command") == command })
			})
		}
		if has(w.earlier) {
			changed = true
			var kept []any
			for _, entry := range objects(hooks.L(w.event)) {
				var list []any
				for _, h := range objects(entry.L("hooks")) {
					if h.S("command") == w.earlier {
						if has(w.command) {
							continue
						}
						h.Set("command", w.command)
					}
					list = append(list, h)
				}
				if len(list) < len(entry.L("hooks")) {
					if len(list) == 0 {
						continue
					}
					entry.Set("hooks", list)
				}
				kept = append(kept, entry)
			}
			hooks.Set(w.event, kept)
		}
		if !has(w.command) {
			command := py.Obj("type", "command", "command", w.command)
			hooks.Set(w.event, append(slices.Clone(hooks.L(w.event)), py.Obj("matcher", w.matcher, "hooks", []any{command})))
			changed = true
		}
	}
	for _, key := range defaults.Keys() {
		if !settings.Has(key) {
			settings.Set(key, defaults.V(key))
			changed = true
		}
	}
	if !changed {
		return "exists", nil
	}
	status := "created"
	if py.Exists(path) {
		status = "updated"
	}
	if err := makeDirs(py.Dir(path)); err != nil {
		return "", err
	}
	return status, writeAtomic(path, jsonIndent(settings)+"\n")
}

// jsonIndent is the JSON text of the files that people read.
func jsonIndent(v any) string { return py.Encode(v, py.Format{Item: ", ", Key: ": ", Indent: 2}) }
