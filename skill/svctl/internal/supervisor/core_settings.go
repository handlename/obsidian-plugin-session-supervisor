package supervisor

import (
	"fmt"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	followUpHeading   = "## Follow-ups"
	followUpTextMax   = 200
	mergeReadyHeading = "## Merge-ready"
	locationsHeading  = "## Locations"
	locationsNote     = "`python3 .supervisor/state_tool.py prepare-dir` and `prepare-worktree` are the only commands that write outside " +
		"this directory: they clone repositories into `clone_root/<host>/<owner>/<repo>`, create work directories " +
		"and project directories (with a guard hook) under `work_root`, and add worker worktrees under " +
		"`worktree_root/<repo>/<slug>`. A missing key uses its default."
	cloudHeading      = "## Cloud"
	workerRuntimeProp = "worker_runtime"
	herdrHeading      = "## Herdr"
	herdrNote         = "Settings for workers started with `hc run` (Herdr). `max_workers`: how many herdr workers may run at once. " +
		"`worker_path`: the PATH workers start with, because hc does not run them through an interactive shell. " +
		"A missing key uses its default (8; the core's PATH)."
	defaultMaxWorkers = 8
)

var (
	followUpKeys         = []string{"on", "text", "close_on"}
	followUpOn           = []string{"pr"}
	followUpPlaceholders = []string{"{label}", "{url}"}
	placeholderRE        = py.Compile(`\{[^{}]*\}`)
	// Per repository: review is `approved` (an approving review decision), `required` (GitHub's required reviews do not
	// block: approved or no review decision) or `any`; ci is `success` (no failing or pending check) or `any`.
	mergeReadyKeys   = []string{"review", "ci"}
	mergeReadyValues = map[string][]string{"review": {"approved", "required", "any"}, "ci": {"success", "any"}}
	repositoryRE     = py.Compile(`[\w.-]+/[\w.-]+`)
	locationKeys     = []string{"clone_root", "work_root", "worktree_root"}
	cloudKeys        = []string{"default_runtime", "mailbox"}
	workerRuntimes   = []string{"local", "cloud"}
	mailboxRE        = py.Compile(`^https://claude\.ai/(?:code/)?artifact/[A-Za-z0-9-]+$`)
	herdrKeys        = []string{"max_workers", "worker_path"}
	positiveRE       = py.Compile(`^[1-9]\d*$`)
	managedNameRE    = py.Compile(`^(?:sv|sv-watch|sv-chat|w-\d+|p-\d+)$`)
	headingRE        = py.Compile(`^#{1,2} `)
	ruleEntryRE      = py.Compile(`^- ([a-z_]+):(.*)$`)
	settingEntryRE   = py.Compile(`^- ([A-Za-z_]+):(.*)$`)
)

func settingLines(text string) []string { return locations.StripIgnored(py.SplitLines(text)) }

func sectionHeads(lines []string, heading string) []int {
	var heads []int
	for i, line := range lines {
		if py.RStrip(line) == heading {
			heads = append(heads, i)
		}
	}
	return heads
}

func sectionEnd(lines []string, head int) int {
	for i := head + 1; i < len(lines); i++ {
		if headingRE.Match(py.RStrip(lines[i])) != nil {
			return i
		}
	}
	return len(lines)
}

type settingLine struct {
	n    int // from 1
	text string
}

// settingSection is the lines under the only `heading`, nil without one.
func settingSection(text, heading string) (section []settingLine, errs problems) {
	lines := settingLines(text)
	heads := sectionHeads(lines, heading)
	if len(heads) == 0 {
		return nil, nil
	}
	for _, i := range heads[1:] {
		errs.add("CLAUDE.md:%d: duplicate '%s' heading", i+1, heading)
	}
	end := sectionEnd(lines, heads[0])
	for i := heads[0] + 1; i < end; i++ {
		section = append(section, settingLine{i + 1, py.RStrip(lines[i])})
	}
	return section, errs
}

func followUpValueProblem(key, value string) string {
	switch {
	case key == "on" && !slices.Contains(followUpOn, value):
		return fmt.Sprintf("on must be one of %s, got %s", py.ReprList(followUpOn), py.Repr(value))
	case key == "close_on" && !slices.Contains(followUpClose, value):
		return fmt.Sprintf("close_on must be one of %s, got %s", py.ReprList(followUpClose), py.Repr(value))
	case key != "text":
		return ""
	case value == "":
		return "text must not be empty"
	case py.Len(value) > followUpTextMax:
		return fmt.Sprintf("text must be at most %d characters", followUpTextMax)
	}
	var unknown []string
	for _, m := range placeholderRE.FindAll(value) {
		if !slices.Contains(followUpPlaceholders, m.Group(0)) {
			unknown = append(unknown, m.Group(0))
		}
	}
	if unknown != nil {
		return "text may use only {label} and {url}, got " + py.ReprList(unknown)
	}
	return ""
}

// parseFollowUps parses the `## Follow-ups` section of CLAUDE.md; errors read `CLAUDE.md:<line>: <message>`. Any error
// makes the rule list empty.
func parseFollowUps(text string) (rules []any, errors []string) {
	section, errs := settingSection(text, followUpHeading)
	if errs != nil {
		return []any{}, errs
	}
	rules = []any{}
	bad := func(n int, format string, a ...any) { errs.add("CLAUDE.md:%d: %s", n, fmt.Sprintf(format, a...)) }
	var rule *Obj // nil before the first heading
	ruleLine, skipped := 0, false
	seen := map[string]bool{}
	finish := func() {
		if rule == nil {
			return
		}
		out := py.Obj("id", rule.V("id"))
		for _, key := range followUpKeys {
			if !rule.Has(key) {
				bad(ruleLine, "rule %s is missing '%s'", py.ReprV(rule.V("id")), key)
			}
			out.Set(key, rule.V(key))
		}
		rules = append(rules, out)
	}
	for _, line := range section {
		if line.text == "" {
			continue
		}
		if id, ok := strings.CutPrefix(line.text, "### "); ok {
			finish()
			id = py.Strip(id)
			rule, ruleLine, skipped = py.Obj("id", id), line.n, false
			if followUpRuleRE.Match(id) == nil {
				bad(line.n, "invalid rule id %s (use lowercase letters, digits and '-', up to 32 characters)", py.Repr(id))
			} else if seen[id] {
				bad(line.n, "duplicate rule id %s", py.Repr(id))
			}
			seen[id] = true
			continue
		}
		if skipped {
			continue
		}
		if rule == nil {
			bad(line.n, "the first entry under '%s' must be a '### <rule-id>' heading", followUpHeading)
			skipped = true
			continue
		}
		m := ruleEntryRE.Match(line.text)
		if m == nil {
			bad(line.n, "expected '- <key>: <value>', got %s", py.Repr(py.Strip(line.text)))
			continue
		}
		key, value := m.Group(1), py.Strip(m.Group(2))
		if !slices.Contains(followUpKeys, key) {
			bad(line.n, "unknown key %s", py.Repr(key))
			continue
		}
		if rule.Has(key) {
			bad(line.n, "duplicate key %s", py.Repr(key))
			continue
		}
		if problem := followUpValueProblem(key, value); problem != "" {
			bad(line.n, "%s", problem)
		}
		rule.Set(key, value)
	}
	finish()
	if errs != nil {
		return []any{}, errs
	}
	return rules, nil
}

func mergeReadyDefault() *Obj { return py.Obj("review", "required", "ci", "success") }

// parseMergeReady parses the `## Merge-ready` section of CLAUDE.md: {repo: {review, ci}}. repo is `owner/name` in lower
// case or `*`; a key a heading leaves out keeps the default. Any error makes the result empty.
func parseMergeReady(text string) (rules *Obj, errors []string) {
	section, errs := settingSection(text, mergeReadyHeading)
	if errs != nil {
		return py.NewObject(), errs
	}
	rules = py.NewObject()
	var rule *Obj
	for _, line := range section {
		if line.text == "" {
			continue
		}
		shown := py.Repr(py.Strip(line.text))
		if repo, ok := strings.CutPrefix(line.text, "### "); ok {
			repo = strings.ToLower(py.Strip(repo))
			if repo != "*" && repositoryRE.FullMatch(repo) == nil {
				errs.add("CLAUDE.md:%d: expected '### <owner>/<repo>' or '### *', got %s", line.n, shown)
			} else if rules.Has(repo) {
				errs.add("CLAUDE.md:%d: duplicate repository %s", line.n, py.Repr(repo))
			}
			rule = mergeReadyDefault()
			rules.Set(repo, rule)
			continue
		}
		m := ruleEntryRE.Match(line.text)
		if rule == nil || m == nil {
			errs.add("CLAUDE.md:%d: expected a '### <owner>/<repo>' heading and '- <key>: <value>' lines, got %s", line.n, shown)
			continue
		}
		key, value := m.Group(1), py.Strip(m.Group(2))
		if allowed, ok := mergeReadyValues[key]; !ok {
			errs.add("CLAUDE.md:%d: unknown key %s (use %s)", line.n, py.Repr(key), py.ReprList(mergeReadyKeys))
		} else if !slices.Contains(allowed, value) {
			errs.add("CLAUDE.md:%d: %s must be one of %s, got %s", line.n, key, py.ReprList(allowed), py.Repr(value))
		} else {
			rule.Set(key, value)
		}
	}
	if errs != nil {
		return py.NewObject(), errs
	}
	return rules, nil
}

// mergeReadyRule is the merge-ready rule of the PR's repository: its own heading, else `*`, else the default.
func mergeReadyRule(rules *Obj, url any) *Obj {
	s, ok := url.(string)
	if !ok {
		py.Raise("TypeError", "expected string or bytes-like object, got '%s'", py.TypeName(url))
	}
	if m := prURLRE.Match(s); m != nil {
		if rule := rules.O(strings.ToLower(m.Group(1) + "/" + m.Group(2))); rule.Len() > 0 {
			return rule
		}
	}
	if rule := rules.O("*"); rule.Len() > 0 {
		return rule
	}
	return mergeReadyDefault()
}

func isStatusContext(check *Obj) bool {
	return check.S("__typename") == "StatusContext" || check.Has("context")
}

func checkFailed(check *Obj) bool {
	if isStatusContext(check) {
		return py.In(check.V("state"), "FAILURE", "ERROR")
	}
	return py.In(check.V("conclusion"), "FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE")
}

func checkPending(check *Obj) bool {
	if isStatusContext(check) {
		return py.In(check.V("state"), "PENDING", "EXPECTED")
	}
	return check.S("status") != "COMPLETED"
}

// prStatus is the status of a pr row from a PR of fetchPRs.
func prStatus(pr, rule *Obj) *Obj {
	state := strings.ToLower(text(py.Or(pr.V("state"), "")))
	if state == "open" && truthyAt(pr, "isDraft") {
		state = "draft"
	}
	review := strings.ToLower(text(py.Or(pr.V("reviewDecision"), "none")))
	var checks []*Obj
	if truthyAt(pr, "statusCheckRollup") {
		checks = objectsAt(pr, "statusCheckRollup")
	}
	ci := "none"
	switch {
	case slices.ContainsFunc(checks, checkFailed):
		ci = "failure"
	case slices.ContainsFunc(checks, checkPending):
		ci = "pending"
	case len(checks) > 0:
		ci = "success"
	}
	ready := state == "open" && pr.S("mergeable") != "CONFLICTING"
	if ready {
		switch wanted := rule.At("review"); {
		case py.Equal(wanted, "approved"):
			ready = review == "approved"
		case py.Equal(wanted, "required"):
			ready = review == "approved" || review == "none"
		case !py.Equal(wanted, "any"):
			py.Raise("KeyError", "%s", py.ReprV(wanted))
		}
		ready = ready && (py.Equal(rule.At("ci"), "any") || ci == "success" || ci == "none")
	}
	return py.Obj("state", state, "review", review, "ci", ci, "ready", ready)
}

// vaultRelative reports whether value is a path relative to the vault without '..' (nor '.', an empty part, or a leading
// / or ~).
func vaultRelative(value string) bool {
	return !strings.HasPrefix(value, "~") &&
		!slices.ContainsFunc(strings.Split(value, "/"), func(part string) bool { return part == "" || part == "." || part == ".." })
}

func parseLocations(text string) (values map[string]string, errors []string) {
	return locations.Parse(text)
}

// namePrefix is the name_prefix of the `## Locations` of CLAUDE.md text, "" without it.
func namePrefix(text string) (string, error) {
	values, errs := parseLocations(text)
	if len(errs) > 0 {
		return "", failLines(errs)
	}
	return values["name_prefix"], nil
}

func claudeMDText(path string) (string, error) {
	if !py.Exists(path) {
		return "", nil
	}
	return py.ReadText(path)
}

func dirNamePrefix(dir string) (string, error) {
	text, err := claudeMDText(py.Join(dir, "CLAUDE.md"))
	if err != nil {
		return "", err
	}
	return namePrefix(text)
}

// ownTerminals is `hc ls` terminals as this supervisor sees them: its own names without the prefix, and no name for a
// terminal named like a managed one without the prefix (another supervisor's). Other terminals keep their names.
func ownTerminals(terminals []any, prefix string) []any {
	if prefix == "" {
		return terminals
	}
	out := []any{}
	for _, item := range terminals {
		t := py.Dict(item)
		name := text(py.Or(t.V("name"), ""))
		if own, ok := strings.CutPrefix(name, prefix); ok {
			t = t.Copy("name", own)
		} else if managedNameRE.Match(name) != nil {
			t = t.Copy("name", nil)
		}
		out = append(out, t)
	}
	return out
}

func defaultLocations(dir string) map[string]string {
	dir = py.NormPath(dir)
	return map[string]string{
		"clone_root":    "~/src",
		"work_root":     py.Join(py.Dir(dir), py.Base(dir)+"-work"),
		"worktree_root": "~/.claude-worktrees",
	}
}

// addMissingLocations returns CLAUDE.md text with each missing `## Locations` key added at its default. Existing values
// are kept.
func addMissingLocations(text, dir string) (string, error) {
	values, errs := parseLocations(text)
	if len(errs) > 0 {
		return "", failLines(errs)
	}
	defaults := defaultLocations(dir)
	var missing []string
	for _, key := range locationKeys {
		if _, ok := values[key]; !ok {
			missing = append(missing, fmt.Sprintf("- %s: %s\n", key, defaults[key]))
		}
	}
	return addSectionLines(text, locationsHeading, locationsNote, missing)
}

// parseSettings reads the `- key: value` lines of a section. check gives the problem of a value, "" for a good one.
func parseSettings(text, heading string, keys []string, check func(key, value string) string) (*Obj, []string) {
	section, errs := settingSection(text, heading)
	values := py.NewObject()
	if errs != nil {
		return values, errs
	}
	for _, line := range section {
		m := settingEntryRE.Match(line.text)
		if m == nil {
			continue
		}
		key, value := m.Group(1), py.Strip(m.Group(2))
		if !slices.Contains(keys, key) {
			errs.add("CLAUDE.md:%d: unknown key %s (use %s)", line.n, py.Repr(key), py.ReprList(keys))
		} else if values.Has(key) {
			errs.add("CLAUDE.md:%d: duplicate key %s", line.n, py.Repr(key))
		} else if problem := check(key, value); problem != "" {
			errs.add("CLAUDE.md:%d: %s", line.n, problem)
		} else {
			values.Set(key, value)
		}
	}
	if errs != nil {
		return py.NewObject(), errs
	}
	return values, nil
}

// parseHerdr parses the `## Herdr` section of CLAUDE.md; max_workers is an integer, worker_path a string.
func parseHerdr(text string) (values *Obj, errors []string) {
	values, errors = parseSettings(text, herdrHeading, herdrKeys, func(key, value string) string {
		if key == "max_workers" && positiveRE.Match(value) == nil {
			return "max_workers must be a positive integer, got " + py.Repr(value)
		}
		if key == "worker_path" && value == "" {
			return "worker_path must not be empty"
		}
		return ""
	})
	if text, ok := values.V("max_workers").(string); ok {
		digits := asciiDigits(text)
		if n, err := strconv.Atoi(digits); err == nil {
			values.Set("max_workers", n)
		} else {
			values.Set("max_workers", py.Int(digits))
		}
	}
	return values, errors
}

// parseCloud parses the `## Cloud` section of CLAUDE.md (references/cloud-workers.md).
func parseCloud(text string) (values *Obj, errors []string) {
	return parseSettings(text, cloudHeading, cloudKeys, func(key, value string) string {
		if key == "default_runtime" && !slices.Contains(workerRuntimes, value) {
			return fmt.Sprintf("default_runtime must be one of %s, got %s", py.ReprList(workerRuntimes), py.Repr(value))
		}
		if key == "mailbox" && mailboxRE.Match(value) == nil {
			return "mailbox must be an artifact URL https://claude.ai/artifact/<id>, got " + py.Repr(value)
		}
		return ""
	})
}

// githubOrigin reports whether the git repository at cwd has its origin on github.com.
func githubOrigin(cwd string) bool {
	result, err := run1("git", "-C", cwd, "remote", "get-url", "origin")
	if err != nil {
		panic(err)
	}
	return result.Code == 0 && strings.Contains(result.Stdout, "github.com")
}

// workerRuntime is {runtime, source} of a new worker of the task: the `worker_runtime` property of the task note, else of
// its project note, else `default_runtime` of `## Cloud`, else local. notes is {uid: text}. With cwd, a cloud answer
// becomes local unless cwd is a git repository on github.com (cloud sessions clone from GitHub).
func workerRuntime(state, notes *Obj, taskID string, cloud *Obj, cwd any, github func(cwd string) bool) (*Obj, error) {
	task := first(listAt(state, "tasks"), taskID)
	if task == nil {
		return nil, fail("%s is not a live task", taskID)
	}
	var runtime any = "local"
	source := "default"
	if truthyAt(cloud, "default_runtime") {
		runtime, source = cloud.V("default_runtime"), "supervisor"
	}
	for _, item := range []struct {
		note  *Obj
		label string
	}{{task, "task"}, {first(projects(state), task.V("project_id")), "project"}} {
		uid := item.note.V("uid")
		requireHashable(uid)
		var body string
		if key, ok := uid.(string); ok {
			body = notes.S(key)
		}
		props, _, _ := parseFrontmatter(body)
		if value := props.V(workerRuntimeProp); value != nil {
			if !py.InStrings(value, workerRuntimes) {
				return nil, fail("%s of the %s note of %s must be one of %s, got %s",
					workerRuntimeProp, item.label, taskID, py.ReprList(workerRuntimes), py.ReprV(value))
			}
			runtime, source = value, item.label
			break
		}
	}
	if py.Equal(runtime, "cloud") && cwd != nil && !github(py.Str(cwd)) {
		return py.Obj("runtime", "local", "source", source,
			"reason", py.Str(cwd)+" is not a git repository with its origin on github.com"), nil
	}
	return py.Obj("runtime", runtime, "source", source), nil
}

// first is the first object of the list with this id, or nil.
func first(list []any, id any) *Obj {
	for _, item := range list {
		if o := py.Dict(item); py.Equal(o.V("id"), id) {
			return o
		}
	}
	return nil
}

// defaultHerdr is the defaults for `## Herdr`. worker_path is set only when mise shims exist and are missing from the
// given PATH. envPath is a string or nil, shims "" for none.
func defaultHerdr(envPath any, shims string) *Obj {
	path, _ := envPath.(string)
	defaults := py.Obj("max_workers", defaultMaxWorkers)
	if shims != "" && !slices.Contains(strings.Split(path, ":"), shims) {
		if path != "" {
			shims += ":" + path
		}
		defaults.Set("worker_path", shims)
	}
	return defaults
}

// addMissingHerdr returns CLAUDE.md text with each missing `## Herdr` key added at its default. Existing values are kept.
func addMissingHerdr(text string, envPath any, shims string) (string, error) {
	values, errs := parseHerdr(text)
	if len(errs) > 0 {
		return "", failLines(errs)
	}
	defaults := defaultHerdr(envPath, shims)
	var missing []string
	for _, key := range herdrKeys {
		if defaults.Has(key) && !values.Has(key) {
			missing = append(missing, fmt.Sprintf("- %s: %s\n", key, py.Str(defaults.V(key))))
		}
	}
	return addSectionLines(text, herdrHeading, herdrNote, missing)
}

func addSectionLines(text, heading, note string, missing []string) (string, error) {
	if len(missing) == 0 {
		return text, nil
	}
	added := strings.Join(missing, "")
	stripped := settingLines(text)
	heads := sectionHeads(stripped, heading)
	if len(heads) == 0 {
		section := heading + "\n\n" + note + "\n\n" + added
		if py.Strip(text) == "" {
			return section, nil
		}
		return strings.TrimRight(text, "\n") + "\n\n" + section, nil
	}
	lines := linesWithEnds(text)
	last, end := heads[0], sectionEnd(stripped, heads[0])
	for i := last; i < end; i++ {
		if py.Strip(lines[i]) != "" {
			last = i
		}
	}
	before, after := strings.Join(lines[:last+1], ""), strings.Join(lines[last+1:], "")
	if !strings.HasSuffix(before, "\n") {
		before += "\n"
	}
	return before + added + after, nil
}

// linesWithEnds is text.splitlines(keepends=True).
func linesWithEnds(text string) []string {
	var out []string
	rest := text
	for _, line := range py.SplitLines(text) {
		n := len(line)
		if strings.HasPrefix(rest[n:], "\r\n") {
			n += 2
		} else {
			_, size := utf8.DecodeRuneInString(rest[n:])
			n += size
		}
		out = append(out, rest[:n])
		rest = rest[n:]
	}
	return out
}
