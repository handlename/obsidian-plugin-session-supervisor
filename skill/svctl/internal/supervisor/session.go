package supervisor

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// Self is the program that the started sessions run as this tool.
var Self = func() string {
	path, err := os.Executable()
	if err != nil {
		return os.Args[0]
	}
	return path
}()

// sessions are the sessions of a supervisor directory: sv, sv-watch, sv-chat, and sv-advisor when ## Locations sets
// advisor, each named with name_prefix and given a pane in herdr_space when set.
type sessions struct {
	dir, prefix, space, advisor string
	// The JSON ids of the space Herdr showed before, of the one the panes go to, and of the tab a new space opens with.
	shown, target, firstTab string
}

// exitCode ends a command with the status of a program that failed; the program printed the reason.
type exitCode int

func (e exitCode) Error() string { return fmt.Sprintf("exit status %d", int(e)) }

// self runs another command of this tool in this process.
func self(out io.Writer, argv ...string) int {
	saved := Stdout
	defer func() { Stdout = saved }()
	Stdout = out
	return Main(argv)
}

func selfOutput(argv ...string) (string, int) {
	var out bytes.Buffer
	code := self(&out, argv...)
	return strings.TrimRight(out.String(), "\n"), code
}

func warn(format string, a ...any) { fmt.Fprintf(Stderr, "warning: "+format+"\n", a...) }

// sessionActions are what `session` does, with the lines of its usage.
var sessionActions = [][]string{
	{"start", "start sv, sv-watch, sv-chat, and sv-advisor (sv must not exist; sv-chat and sv-advisor only when they",
		"do not exist, sv-advisor only with advisor in ## Locations),",
		"resume the project managers a restart left as a shell or removed, and give the live ones a pane"},
	{"restart", "end sv-watch and sv, then start them again (sv-chat and sv-advisor are left as they are),",
		"resume the project managers a restart left as a shell or removed, and give the live ones a pane"},
	{"stop", "end sv-watch, sv, sv-chat, and sv-advisor (workers and managers keep running)"},
	{"chat", "end sv-chat, then start it again"},
	{"advisor", "end sv-advisor, then start it again (needs advisor in ## Locations)"},
}

func sessionActionNames() []string {
	var names []string
	for _, action := range sessionActions {
		names = append(names, action[0])
	}
	return names
}

func sessionUsage() string {
	text := "usage: svctl session " + strings.Join(sessionActionNames(), "|") + " [--dir <supervisor directory>]\n" +
		"Run it from a Herdr terminal other than sv. Without --dir it is the directory that this svctl is installed in.\n"
	for _, action := range sessionActions {
		text += fmt.Sprintf("  %-8s %s\n", action[0], strings.Join(action[1:], "\n"+strings.Repeat(" ", 11)))
	}
	return text
}

// ownDirectory is the supervisor directory whose .supervisor folder holds this svctl.
func ownDirectory() (string, error) {
	// As it was called first, so that a directory reached through a link keeps the name the user gave.
	for _, path := range []string{Self, py.RealPath(Self)} {
		if folder := filepath.Dir(path); filepath.Base(folder) == ".supervisor" {
			return filepath.Dir(folder), nil
		}
	}
	return "", fail("%s is not installed in a supervisor directory; name the directory with --dir", Self)
}

func cmdSession(a args.Values) (int, error) {
	dir, err := filepath.Abs(a.S("dir"))
	if !a.Given("dir") {
		dir, err = ownDirectory()
	}
	if err != nil {
		return 1, err
	}
	s := &sessions{dir: dir}
	// An invalid ## Locations stops here, before anything starts under a wrong name.
	for _, location := range []struct {
		key   string
		value *string
	}{{"name_prefix", &s.prefix}, {"herdr_space", &s.space}, {"advisor", &s.advisor}} {
		var code int
		if *location.value, code = selfOutput("locations", "--dir", dir, "--key", location.key); code != 0 {
			return code, nil
		}
	}
	err = s.act(a.S("action"))
	if err == nil {
		err = visible("hc", "ls")
	}
	if code, ok := err.(exitCode); ok {
		return int(code), nil
	}
	return 0, err
}

func (s *sessions) act(action string) error {
	sv, watch, chat, advisor := s.prefix+"sv", s.prefix+"sv-watch", s.prefix+"sv-chat", s.prefix+"sv-advisor"
	switch action {
	case "start":
		if succeeds("hc", "get", sv) {
			return fail("%s exists; use restart", sv)
		}
		end(watch)
		s.useSpace()
		if err := s.startSv(); err != nil {
			return err
		}
		if !succeeds("hc", "get", chat) {
			// sv runs by now, so what follows is started also without sv-chat.
			if err := s.startChat(); err != nil {
				warn("%s: %v", chat, err)
			}
		}
		if s.advisor != "" && !succeeds("hc", "get", advisor) {
			if err := s.startAdvisor(); err != nil {
				warn("%s: %v", advisor, err)
			}
		}
		return s.keepManagersAndLeave()
	case "restart":
		end(watch, sv)
		s.useSpace()
		if err := s.startSv(); err != nil {
			return err
		}
		return s.keepManagersAndLeave()
	case "stop":
		end(watch, sv, chat, advisor)
		return nil
	case "chat":
		end(chat)
		s.useSpace()
		if err := s.startChat(); err != nil {
			return err
		}
	case "advisor":
		if s.advisor == "" {
			return fail("no advisor in the ## Locations of %s/CLAUDE.md", s.dir)
		}
		end(advisor)
		s.useSpace()
		if err := s.startAdvisor(); err != nil {
			return err
		}
	}
	s.leaveSpace()
	return nil
}

func (s *sessions) keepManagersAndLeave() error {
	if err := s.keepManagers(); err != nil {
		return err
	}
	s.leaveSpace()
	return nil
}

// visible runs a program whose output goes to the user.
func visible(argv ...string) error {
	done, err := Run(Command{Argv: argv, Inherit: true})
	if err == nil && done.Code != 0 {
		return exitCode(done.Code)
	}
	return err
}

func succeeds(argv ...string) bool {
	done, err := run1(argv...)
	return err == nil && done.Code == 0
}

// answer runs a program and returns the JSON object it prints. What it says on stderr goes to the user.
func answer(argv ...string) (*Obj, error) {
	object, stderr, err := quietAnswer(argv...)
	fmt.Fprint(Stderr, stderr)
	return object, err
}

func quietAnswer(argv ...string) (object *Obj, stderr string, err error) {
	done, err := run1(argv...)
	if err != nil {
		return nil, "", err
	}
	value, err := py.Decode(done.Stdout)
	object, ok := value.(*Obj)
	if done.Code != 0 || err != nil || !ok {
		return nil, done.Stderr, fail("%s failed", strings.Join(argv, " "))
	}
	return object, done.Stderr, nil
}

// do runs an operation of herdr-app and returns what it printed.
func do(argv ...string) (string, bool) {
	done, err := run1(append([]string{"herdr-app", "do"}, argv...)...)
	if err != nil {
		return errorText(err), false
	}
	return strings.TrimRight(done.Stdout+done.Stderr, "\n"), done.Code == 0
}

func end(terminals ...string) {
	for _, t := range terminals {
		_, _ = run1("hc", "kill", t)
		_, _ = run1("hc", "rm", t)
	}
}

const pause = 500 * time.Millisecond

// keep gives the terminal a pane (a tab) in the Herdr window, as `hc run --bg` starts it without one.
// Right after `hc run` the window may not know the terminal yet, so this retries for about 5 seconds.
func (s *sessions) keep(terminal string) error {
	found, err := answer("hc", "get", terminal, "--json")
	if err != nil {
		return err
	}
	id := py.Str(found.At("address"))
	var out string
	for range 10 {
		var ok bool
		if out, ok = do("terminal.keep", "--terminal", id); ok {
			if s.space != "" {
				waitPane(terminal)
			}
			return nil
		}
		Sleep(pause)
	}
	warn("herdr-app do terminal.keep --terminal %s failed: %s", id, out)
	warn("give %s a pane in Herdr (run the command above by hand)", terminal)
	return nil
}

// waitPane waits up to about 5 seconds for the pane, because terminal.keep answers before it exists ("pending"). Until
// then, leaveSpace's closing the first tab could end the space (and the pane with it), and showing another space could
// put the pane there.
func waitPane(terminal string) {
	for range 10 {
		if found, err := answer("hc", "get", terminal, "--json"); err == nil && found.O("labels").Has("herdr.tab") {
			return
		}
		Sleep(pause)
	}
	warn("%s has no pane in Herdr yet", terminal)
}

// resumed waits up to about 10 seconds for the terminal to run the resumed manager: live, with claude in the foreground
// (hc get gives no agent; status.app becomes claude-code once Claude Code reports).
func resumed(terminal string) bool {
	for range 20 {
		Sleep(pause)
		t, _, err := quietAnswer("hc", "get", terminal, "--json")
		if err != nil || t.S("state") != "live" {
			continue
		}
		program := ""
		if argv := t.O("foreground").L("argv"); len(argv) > 0 {
			program, _ = argv[0].(string)
		}
		if py.Base(program) == "claude" || t.O("status").S("app") == "claude-code" {
			return true
		}
	}
	return false
}

// quoteWord writes text as one word that sh, bash, zsh, and fish all read back.
func quoteWord(text string) string { return "'" + strings.ReplaceAll(text, "'", `'\''`) + "'" }

func withoutEnv(names ...string) []string {
	return slices.DeleteFunc(os.Environ(), func(pair string) bool {
		name, _, _ := strings.Cut(pair, "=")
		return slices.Contains(names, name)
	})
}

func loginShells() []string {
	shell, ok := os.LookupEnv("SHELL")
	if !ok {
		shell = "sh"
	}
	return []string{"sh", "bash", "zsh", "fish", "nu", "dash", "ksh", "tcsh", "csh", "elvish", "xonsh", py.Base(shell)}
}

// keepManagers gives the live project managers a pane again: they run under sv, so their panes go with it.
// After a Herdr restart a kept manager's terminal holds only a shell (hc keep): resume the manager's conversation in
// that shell first (launch-plan --resume --exec), so that the terminal keeps its address and the workers started under
// the manager (their parent, fixed at start) stay under it in Herdr. When the terminal does not switch to the manager,
// end it and resume the manager in a new one under sv. Only a login shell counts: a running manager shows claude-code, or
// env while hc has not recognized it yet, and must not be ended. A manager whose terminal is gone altogether (a machine
// restart, for example) is resumed in a new one under sv first (vanished-managers); one whose resume does not come up, or
// whose terminal finished, is left to the supervisor (references/projects.md 6.12).
func (s *sessions) keepManagers() error {
	state, claudeMD := s.dir+"/state.json", s.dir+"/CLAUDE.md"
	launch := func(ident string) []string {
		return []string{"launch-plan", "--state", state, "--claude-md", claudeMD, "--worker", ident, "--resume"}
	}
	// The time from which state_tool counts the waits for a manager anew.
	mark := func() bool {
		if err := os.WriteFile(s.dir+"/.supervisor/managers-resumed", nil, 0o666); err != nil {
			warn("%s", errorText(err))
			return false
		}
		return true
	}
	vanished, _ := selfOutput("vanished-managers", "--state", state)
	for _, ident := range strings.Fields(vanished) {
		if self(io.Discard, append(launch(ident), "--run")...) != 0 || !mark() {
			warn("could not resume the project manager %s%s", s.prefix, ident)
		}
	}
	list, err := answer("hc", "ls", "--json")
	if err != nil {
		warn("%s", errorText(err))
		return nil
	}
	name, shells := py.Compile(py.Escape(s.prefix)+"p-[0-9]{4}"), loginShells()
	for _, item := range list.L("terminals") {
		found := py.Dict(item)
		terminal := found.S("name")
		if name.FullMatch(terminal) == nil {
			continue
		}
		if slices.Contains(shells, py.Base(found.S("agent"))) {
			argv := launch(strings.TrimPrefix(terminal, s.prefix))
			if self(io.Discard, argv...) != 0 {
				end(terminal)
				warn("could not resume the project manager %s", terminal)
				continue
			}
			line := "exec " + quoteWord(Self)
			for _, word := range append(argv, "--exec") {
				line += " " + quoteWord(word)
			}
			// hc send from a terminal wraps the text in an <hc from="..."> tag that the shell cannot run, so it is sent without
			// this terminal's identity.
			sent, err := Run(Command{Argv: []string{"hc", "send", terminal, line}, Env: withoutEnv("HC_TERMINAL_ID", "HC_SCOPE")})
			fmt.Fprint(Stderr, sent.Stderr)
			if err != nil || sent.Code != 0 || !resumed(terminal) {
				warn("could not resume %s in its terminal; resuming it in a new one (its workers lose it as parent)", terminal)
				end(terminal)
				if self(io.Discard, append(argv, "--run")...) != 0 {
					warn("could not resume the project manager %s", terminal)
					continue
				}
			}
			mark()
		}
		if err := s.keep(terminal); err != nil {
			return err
		}
	}
	return nil
}

// spaceIDs are the JSON ids of the Herdr spaces that `wanted` accepts.
func spaceIDs(wanted func(space *Obj) bool) ([]string, bool) {
	list, err := answer("herdr-app", "ls")
	if err != nil {
		return nil, false
	}
	var ids []string
	for _, space := range list.L("spaces") {
		if space := py.Dict(space); wanted(space) {
			ids = append(ids, py.Encode(space.At("id"), py.Default))
		}
	}
	return ids, true
}

// useSpace selects herdr_space (creating it when missing) so that keep gives the panes there. A failure only warns.
func (s *sessions) useSpace() {
	if s.space == "" {
		return
	}
	named := func(space *Obj) bool { return space.S("name") == s.space }
	shown, ok := spaceIDs(func(space *Obj) bool { return py.Truthy(space.V("active")) })
	var ids []string
	if ok {
		ids, ok = spaceIDs(named)
	}
	if !ok {
		warn("herdr-app ls failed; the panes go to the current space, not %s", s.space)
		return
	}
	var created []string
	if len(ids) == 0 {
		out, ok := do("space.new", py.Encode(py.Obj("name", s.space, "focus", false), py.Default))
		if ok {
			ids, ok = spaceIDs(named)
		}
		if !ok || len(ids) == 0 {
			warn("could not create the Herdr space %s: %s; the panes go to the current space", s.space, out)
			return
		}
		created = ids
		if made, err := py.Decode(out); err == nil {
			if made, ok := made.(*Obj); ok && made.Has("tab") {
				s.firstTab = py.Encode(made.V("tab"), py.Default)
			}
		}
	}
	if len(ids) > 1 {
		warn("%d Herdr spaces are named %s; using the first (%s)", len(ids), s.space, ids[0])
	}
	s.shown, s.target = strings.Join(shown, "\n"), ids[0]
	if out, ok := do("space.select", `{"id": `+s.target+`}`); !ok {
		s.shown, s.firstTab = "", ""
		warn("herdr-app do space.select failed: %s; the panes go to the current space", out)
		// Close only a space this run created, never one the user had.
		for _, id := range created {
			do("space.close", `{"id": `+id+`, "confirmed": true}`)
		}
	}
}

// leaveSpace runs after the panes are given: it closes the shell tab that space.new opens in a space this run created
// (keeping it from being the space's only tab is why this waits), and shows again the space Herdr showed before.
func (s *sessions) leaveSpace() {
	if s.firstTab != "" {
		if _, ok := do("tab.close", `{"id": `+s.firstTab+`, "confirmed": true}`); !ok {
			warn("could not close the first tab of the new Herdr space %s", s.space)
		}
	}
	if s.shown != "" && s.shown != s.target {
		if _, ok := do("space.select", `{"id": `+s.shown+`}`); !ok {
			warn("could not show the Herdr space shown before")
		}
	}
}

func hcRun(name, cwd string, rest ...string) error {
	return visible(append([]string{"hc", "run", "--bg", "--no-parent", "--name", name, "--cwd", cwd, "env", "PATH=" + os.Getenv("PATH"), "claude"},
		rest...)...)
}

func (s *sessions) startSv() error {
	// The system prompt survives compaction, so sv always has its core rules.
	path := s.dir + "/.supervisor/core-rules.md"
	var argv []string
	if rules, err := os.ReadFile(path); err == nil && len(rules) > 0 {
		argv = []string{"--append-system-prompt", strings.TrimRight(string(rules), "\n")}
	} else {
		warn("%s is missing; run setup to install it", path)
	}
	sv := s.prefix + "sv"
	if err := hcRun(sv, s.dir, append(argv, "--model", "opus", "--permission-mode", "auto", "session-supervisor skill で監督を再開してください")...); err != nil {
		return err
	}
	if err := visible("hc", "run", "--bg", "--name", sv+"-watch", "--parent", sv, "--label", "sv=watch", "--outlive-parent", "--cwd", s.dir,
		Self, "watch-vault", "--state", "state.json", "--notify", sv, "--interval", "10"); err != nil {
		return err
	}
	return s.keep(sv)
}

func (s *sessions) startChat() error {
	chat := s.prefix + "sv-chat"
	if err := hcRun(chat, s.dir+"/chat", "--model", "opus", "--permission-mode", "auto"); err != nil {
		return err
	}
	return s.keep(chat)
}

// startAdvisor starts a new conversation in the advisor directory, with its brief as an appended system prompt so that
// it survives compaction. An invalid advisor only warns, so that the other sessions still start.
func (s *sessions) startAdvisor() error {
	brief, code := selfOutput("advisor-brief", "--dir", s.dir)
	if code != 0 {
		warn("sv-advisor not started; fix advisor in the ## Locations of %s/CLAUDE.md", s.dir)
		return nil
	}
	advisor := s.prefix + "sv-advisor"
	if err := hcRun(advisor, s.advisor, "--model", "opus", "--permission-mode", "auto", "--append-system-prompt", brief); err != nil {
		return err
	}
	return s.keep(advisor)
}
