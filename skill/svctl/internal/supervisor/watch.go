package supervisor

import (
	"math"
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	watchedNameRE  = py.Compile(`^(w-\d+|p-\d+)$`)
	projectTitleRE = py.Compile(`^P-\d+\s+`)
)

// watchTimeout ends a gh or hc that hangs: sv-watch is the only fallback for lost signals and must not stop.
const watchTimeout = 120 * time.Second

// watchMemo is what sv-watch keeps between its ticks: what it already sent, and what it need not read again.
type watchMemo struct {
	notes     []string          // the signatures of the note events
	sessions  map[string]string // the change of each terminal that was forwarded
	outbox    []string          // the messages whose send has not succeeded yet
	attention map[string]attentionDue
	refs      refCache
	prAt      float64 // when the PRs were read last
	perms     map[[2]string]string
	prSeen    map[string]any
	prStatus  map[string][]any
	prProblem map[string]any
}

func newWatchMemo() *watchMemo {
	return &watchMemo{sessions: map[string]string{}, attention: map[string]attentionDue{}, prAt: math.Inf(-1), perms: map[[2]string]string{},
		prSeen: map[string]any{}, prStatus: map[string][]any{}, prProblem: map[string]any{}}
}

// watchMessages are the messages for the supervisor from one watch tick.
//
// Notes: one message that names the notes with an event that the last tick did not have. Sessions: one message per newly
// blocked or finished herdr terminal whose parent is not the current supervisor terminal (hc tells its own children's
// parent).
func watchMessages(scan *Obj, terminals []any, notifyAddress any, memo *watchMemo) []string {
	messages, uids := []string{}, map[string]bool{}
	var signatures []string
	for _, e := range objectsAt(scan, "events") {
		signature := py.Encode([]any{e.V("uid"), e.V("event"), e.V("ack")}, py.Format{Item: ", ", Key: ": ", ASCII: true, Sort: true})
		signatures = append(signatures, signature)
		if !slices.Contains(memo.notes, signature) {
			if py.Truthy(e.V("uid")) {
				uids[py.Str(e.V("uid"))] = true
			}
			if len(messages) == 0 {
				messages = append(messages, "")
			}
		}
	}
	if len(messages) > 0 {
		messages[0] = "notes: " + strings.Join(sortedKeys(uids), " ")
	}
	memo.notes = signatures
	for _, t := range terminalObjects(terminals) {
		name := t.S("name")
		if watchedNameRE.Match(name) == nil {
			continue
		}
		change := ""
		if t.S("state") == "finished" {
			change = "finished"
		} else if statusWord(t) == "blocked" {
			change = "blocked"
		} else {
			delete(memo.sessions, name)
			continue
		}
		address := py.Str(t.V("address"))
		if memo.sessions[name] == address+":"+change {
			continue
		}
		memo.sessions[name] = address + ":" + change
		if !py.Equal(t.V("parent"), notifyAddress) {
			messages = append(messages, "worker: "+name+" "+change+" (hc read "+address+")")
		}
	}
	return messages
}

// tabRenames are [tab id, new name] for each Herdr tab that is still named after the herdr worker or manager in it, as
// Herdr names the tab when the user gives that terminal a pane: `w-NNNN <task title>` / `p-NNNN <project name>` (with the
// name_prefix). A tab the user named otherwise is left alone. spaces: `herdr-app ls` spaces.
func tabRenames(state *Obj, spaces []any, prefix string) []any {
	purpose := py.NewObject()
	for _, w := range objectsAt(state, "workers") {
		if w.S("runtime") == "herdr" && py.Truthy(w.V("handle")) {
			purpose.Set(prefix+py.Str(w.V("handle")), w.V("title"))
		}
	}
	for _, p := range objects(projects(state)) {
		if m := orEmpty(p.V("manager")); m.S("runtime") == "herdr" {
			// A v2 state keeps the project name only in the manager's title `P-NNNN <name>` (the note holds the name).
			purpose.Set(prefix+managerHandle(p), projectTitleRE.Sub(m.S("title"), func(*py.M) string { return "" }))
		}
	}
	out := []any{}
	for _, space := range objects(spaces) {
		for _, tab := range objectsAt(space, "tabs") {
			name := tab.S("name")
			if py.Truthy(purpose.V(name)) && firstWith(objectsAt(tab, "terminals"), "name", name) != nil {
				out = append(out, []any{tab.V("id"), name + " " + py.Str(purpose.V(name))})
			}
		}
	}
	return out
}

// renameTabs renames the Herdr tabs of tabRenames. Without a Herdr window (`herdr-app ls` fails) there is nothing to do.
func renameTabs(state *Obj, run runner, prefix string) ([]any, error) {
	listing, err := hcJSONWith(run, "herdr-app", "ls")
	if stateValueOrOS(err) {
		return []any{}, nil
	} else if err != nil {
		return nil, err
	}
	renames := tabRenames(state, listAt(py.Dict(listing), "spaces"), prefix)
	for _, rename := range renames {
		pair := rename.([]any)
		argv := []string{"herdr-app", "do", "tab.rename", jsonLine(py.Obj("id", pair[0], "name", pair[1]))}
		done, err := run(argv...)
		if err != nil {
			return nil, err
		}
		if done.Code != 0 {
			return nil, exitError(argv, done)
		}
	}
	return renames, nil
}

// watchTick is one tick of watch-vault: scan notes, read hc, send the messages, read the tracked PRs (at most every
// prInterval seconds), name the Herdr tabs of kept sessions. It writes nothing of the supervisor. What is still unhandled
// after grace seconds is named in an `attention:` message, in case its signal was lost. A message stays in memo.outbox
// until its send succeeds (hc refuses while notify shows a dialog). It returns the messages sent.
func watchTick(statePath, notify string, run runner, memo *watchMemo, prInterval float64, clock func() float64, grace float64) ([]string, error) {
	state, err := readStateV3(statePath)
	if err != nil {
		return nil, err
	}
	dir := supervisorDir(statePath)
	prefix, err := dirNamePrefix(dir)
	if err != nil {
		return nil, err
	}
	if notify == "" {
		notify = prefix + "sv"
	}
	vault, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		return nil, err
	}
	scan, err := notesScan(state, texts, uids, vault)
	if err != nil {
		return nil, err
	}
	listing, err := hcJSONWith(run, "hc", "ls", "--all", "--json")
	if err != nil {
		return nil, err
	}
	terminals := terminalsOf(listing, prefix)
	target, err := hcJSONWith(run, "hc", "get", notify, "--json")
	if err != nil {
		return nil, err
	}
	queue := func(messages []string) {
		// Compared with the outbox as it grows, like the generator of the Python version.
		for _, m := range messages {
			if !slices.Contains(memo.outbox, m) {
				memo.outbox = append(memo.outbox, m)
			}
		}
	}
	queue(watchMessages(scan, terminals, py.Dict(target).V("address"), memo))
	notes := notesByUID(texts, uids)
	err = catching(func() error {
		entries, problems, err := pendingChat(statePath)
		if err != nil {
			return err
		}
		view := joinView(state, notes)
		found := turnStart(view, scan, []any{entries, py.List(problems)}, terminals, refReader(state, &memo.refs), nowText(), prefix, managersResumedAt(statePath))
		text, err := claudeMDText(py.Join(dir, "CLAUDE.md"))
		if err != nil {
			return err
		}
		limit := defaultMaxWorkers
		if herdr, _ := parseHerdr(text); herdr.Has("max_workers") {
			limit, _ = py.ToInt(herdr.V("max_workers"))
		}
		if message := attentionMessage(attention(found, view, limit), memo.attention, clock(), grace); message != nil {
			queue([]string{message.(string)})
		}
		return nil
	})
	if err != nil { // the other messages must still go out
		warn("attention: %s", exceptionText(err))
	}
	if clock()-memo.prAt >= prInterval {
		memo.prAt = clock()
		err := catching(func() error { return pollPRs(statePath, state, notes, run, memo, queue) })
		if stateValueOrOS(err) {
			warn("%s", errorText(err))
		} else if err != nil {
			return nil, err
		}
	}
	sent := []string{}
	for len(memo.outbox) > 0 {
		done, err := run("hc", "send", notify, memo.outbox[0])
		if err != nil {
			return nil, err
		}
		if done.Code != 0 {
			warn("hc send %s exited with %d, %d message(s) kept: %s", notify, done.Code, len(memo.outbox), errorOutput(done))
			break
		}
		sent, memo.outbox = append(sent, memo.outbox[0]), memo.outbox[1:]
	}
	_, err = renameTabs(state, run, prefix)
	return sent, err
}

func pollPRs(statePath string, state, notes *Obj, run runner, memo *watchMemo, queue func([]string)) error {
	var urls []string
	for _, tracked := range prStatusRows(state, notes) {
		urls = append(urls, tracked.row.S("url"))
	}
	prs, err := fetchPRs(run, urls)
	if err != nil {
		return err
	}
	comments, err := prCommentPoll(state, notes, prs, run, memo)
	if err != nil {
		return err
	}
	queue(comments)
	queue(prStatusPoll(state, notes, prs, memo, readMergeReadyRules(statePath)))
	return nil
}

// timeoutError is subprocess.TimeoutExpired with its text.
type timeoutError struct{ argv []string }

func (e *timeoutError) Error() string {
	return "Command '" + py.ReprList(e.argv) + "' timed out after 120 seconds"
}
func (e *timeoutError) Is(target error) bool { return target == ErrTimeout }

func runWatch(argv ...string) (Result, error) {
	done, err := Run(Command{Argv: argv, Timeout: watchTimeout})
	if err == ErrTimeout {
		err = &timeoutError{argv}
	}
	return done, err
}

func cmdWatchVault(a args.Values) (int, error) {
	memo, start := newWatchMemo(), time.Now()
	clock := func() float64 { return time.Since(start).Seconds() }
	for {
		err := catching(func() error {
			_, err := watchTick(a.S("state"), a.S("notify"), runWatch, memo, a.Float("pr-interval"), clock, a.Float("grace"))
			return err
		})
		if err != nil { // sv-watch must outlive any single bad note or answer
			warn("%s", exceptionText(err))
		}
		if a.Flag("once") {
			return 0, nil
		}
		Sleep(time.Duration(a.Float("interval") * float64(time.Second)))
	}
}
