package guard

import (
	"iter"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func set(words string) map[string]bool {
	out := map[string]bool{}
	for _, w := range strings.Fields(words) {
		out[w] = true
	}
	return out
}

var (
	shells = set("sh bash zsh")
	// setup.sh starts svctl setup, so the chat session may not run it either.
	stateTools   = set("state_tool.py svctl setup.sh")
	valueOptions = map[string][]string{
		"git": {"-C", "-c", "--git-dir", "--work-tree", "--namespace"},
		"jj":  {"-R", "--repository", "--at-op", "--at-operation", "--color", "--config", "--config-file"},
		"gh":  {"-R", "--repo"},
		"hc":  nil,
	}
	hcDeny        = set("keys exec attach server update machine file put connect")
	chatHCAllow   = set("ls get read events wait")
	chatToolAllow = []string{"chat-send", "chat-wait", "digest", "note-show", "version"}

	// Terminal names after the name_prefix. A digit is any Unicode decimal digit, as `\d` of Python.
	hcKillRE = regexp.MustCompile(`^(?:w-\p{Nd}+|p-\p{Nd}+|sv-watch)$`)
	hcSendRE = regexp.MustCompile(`^(?:sv|sv-watch|sv-chat|w-\p{Nd}+|p-\p{Nd}+)$`)
	hcAddrRE = regexp.MustCompile(`^t\p{Nd}+$`)

	gitDeny = set("commit push pull fetch merge rebase reset add rm mv cherry-pick revert checkout switch restore " +
		"clean apply am format-patch update-ref gc prune filter-branch init clone")
	gitDenyActions = map[string]map[string]bool{
		"worktree": set("add remove move prune repair lock unlock"),
		"remote":   set("add remove rm rename set-url set-head set-branches prune update"),
		"reflog":   set("expire delete"),
	}
	gitAllowActions = map[string]map[string]bool{
		"stash":     set("list show"),
		"notes":     set("list show"),
		"submodule": set("status summary"),
	}
	gitTagFlags     = set("-d -a -s -f -m")
	gitTagListFlags = set("--list -l --contains --no-contains --merged --no-merged --points-at")
	gitBranchFlags  = set("-d -D --delete -m -M --move -c -C --copy -f --force -u --set-upstream-to --unset-upstream --edit-description")
	// With a name after the format, `git branch --format` creates that branch: it is no list flag.
	gitBranchValueOptions = []string{"--format", "--sort"}
	gitBranchListFlags    = set("--list -l --contains --merged --no-merged --points-at")
	gitConfigWriteFlags   = set("--unset --unset-all --add --replace-all --rename-section --remove-section -e --edit")

	jjDeny = set("commit ci describe desc new edit squash split abandon rebase restore resolve duplicate backout " +
		"revert absorb diffedit fix sign unsign parallelize simplify-parents metaedit undo redo init git")
	jjDenyActions = map[string]map[string]bool{
		"file":   set("chmod track untrack"),
		"config": set("set unset edit"),
	}
	jjAllowActions = map[string]map[string]bool{
		"bookmark":  set("list"),
		"b":         set("list"),
		"branch":    set("list"),
		"tag":       set("list"),
		"op":        set("log show diff"),
		"operation": set("log show diff"),
		"workspace": set("list root"),
	}
	ghDenyActions = map[string]map[string]bool{
		"pr":       set("create new merge edit close reopen comment review ready lock unlock checkout update-branch"),
		"issue":    set("create new edit close reopen comment delete transfer pin unpin lock unlock develop"),
		"repo":     set("create new edit delete fork clone rename archive unarchive sync set-default"),
		"release":  set("create new edit delete upload delete-asset"),
		"label":    set("create edit delete clone"),
		"secret":   set("set delete"),
		"variable": set("set delete"),
		"workflow": set("run enable disable"),
		"run":      set("rerun cancel delete"),
		"gist":     set("create edit delete"),
	}
	ghAPIFieldFlags = set("-f -F --field --raw-field --input")
)

// Terminals says which terminals the guarded session may send to, kill, and remove by their name_prefix.
type Terminals struct {
	unchecked bool // a manager or chat: no send target is checked
	unknown   bool // `## Locations` is unreadable: none is allowed
	prefix    string
}

// BashViolations returns the deny-list matches of git / jj / gh / hc in a Bash command. A guardrail, not a security
// boundary.
func BashViolations(command, role string, t Terminals) []string {
	command = strings.ReplaceAll(command, "\\\n", "")
	tokens, err := py.ShellTokens(command)
	if err != nil {
		if namesTool(command) {
			return []string{"unparsable command (could not parse; quote the command correctly or split it)"}
		}
		return nil
	}
	var violations []string
	scanned := command
	for _, segment := range segments(tokens) {
		words := stripRedirections(segment)
		literal := quotedSendText(words, command)
		for _, text := range literal {
			scanned = strings.Replace(scanned, "'"+text+"'", "", 1)
		}
		var kept []string
		for _, tok := range segment {
			if !slices.Contains(literal, tok) {
				kept = append(kept, tok)
			}
		}
		text := strings.Join(kept, " ")
		if (strings.Contains(text, "`") || strings.Contains(text, "$(")) && namesTool(text) {
			violations = append(violations, "command substitution (split the command; command substitution around git/jj/gh/hc is not inspected)")
			continue
		}
		violations = append(violations, shellCViolations(words, role, t)...)
		if v := toolViolation(words, role, t); v != "" {
			violations = append(violations, v)
		}
	}
	named := strings.Join(violations, " ")
	for _, sub := range hiddenHC(scanned) {
		if !strings.Contains(named, "hc "+sub+" ") {
			violations = append(violations, "hc "+sub+" (the supervisor never types into, attaches to or manages terminals directly)")
		}
	}
	return violations
}

// wordsAt yields the text after each occurrence of name that stands alone: not after `\w`, `.`, `/` or `-`, and not
// before `\w`, `.` or `-`. It must stay linear: a guard that takes too long does not block.
func wordsAt(text, name string) iter.Seq[string] {
	inName := func(r rune) bool { return py.IsWord(r) || r == '.' || r == '-' }
	return func(yield func(string) bool) {
		for start := 0; ; {
			i := strings.Index(text[start:], name)
			if i < 0 {
				return
			}
			i += start
			start = i + len(name)
			before, n := utf8.DecodeLastRuneInString(text[:i])
			after, m := utf8.DecodeRuneInString(text[start:])
			if n > 0 && (inName(before) || before == '/') || m > 0 && inName(after) {
				continue
			}
			if !yield(text[start:]) {
				return
			}
		}
	}
}

func namesTool(text string) bool {
	for tool := range valueOptions {
		for range wordsAt(text, tool) {
			return true
		}
	}
	return false
}

// hiddenHC finds the denied hc subcommands also where tokens cannot see them, e.g. a Python list ['hc', 'keys', ...].
func hiddenHC(text string) []string {
	var found []string
	quote := func(s string) string {
		if s != "" && (s[0] == '\'' || s[0] == '"') {
			return s[1:]
		}
		return s
	}
	for rest := range wordsAt(text, "hc") {
		rest = py.LStrip(strings.TrimPrefix(py.LStrip(quote(rest)), ","))
		rest = quote(rest)
		sub := rest[:len(rest)-len(strings.TrimLeftFunc(rest, func(r rune) bool { return py.IsWord(r) || r == '-' }))]
		if hcDeny[sub] && !slices.Contains(found, sub) {
			found = append(found, sub)
		}
	}
	slices.Sort(found)
	return found
}

func only(tok, chars string) bool { return tok != "" && strings.Trim(tok, chars) == "" }

// segments splits the tokens at separators. Adjacent punctuation is one token (`&&\n`, `;;`), so any token made only
// of separator characters separates.
func segments(tokens []string) [][]string {
	var out [][]string
	var current []string
	for _, tok := range append(slices.Clone(tokens), ";") {
		if !only(tok, ";&|()\n") {
			current = append(current, tok)
			continue
		}
		if current != nil {
			out = append(out, current)
		}
		current = nil
	}
	return out
}

func stripRedirections(segment []string) []string {
	var words []string
	for i := 0; i < len(segment); i++ {
		tok := segment[i]
		if only(tok, "<>&|") && strings.ContainsAny(tok, "<>") {
			if n := len(words); n > 0 && py.IsDigits(words[n-1]) {
				words = words[:n-1]
			}
			i++ // its target
			continue
		}
		words = append(words, tok)
	}
	return words
}

// positionals are the arguments that are neither options nor the separate value of one of valueOptions.
func positionals(args []string, valueOptions ...string) []string {
	var out []string
	for i, a := range args {
		if !strings.HasPrefix(a, "-") && !(i > 0 && slices.Contains(valueOptions, args[i-1])) {
			out = append(out, a)
		}
	}
	return out
}

func first(items []string) string {
	if len(items) == 0 {
		return ""
	}
	return items[0]
}

func hasFlag(args []string, flags map[string]bool) bool {
	return slices.ContainsFunc(args, func(a string) bool {
		if strings.HasPrefix(a, "--") {
			a, _, _ = strings.Cut(a, "=")
		}
		return flags[a]
	})
}

func splitSubcommand(tool string, args []string) (sub string, rest []string) {
	i := 0
	for i < len(args) && strings.HasPrefix(args[i], "-") {
		if slices.Contains(valueOptions[tool], args[i]) {
			i++
		}
		i++
	}
	if i >= len(args) {
		return "", nil
	}
	return args[i], args[i+1:]
}

func actionViolation(sub string, pos []string, deny, allow map[string]map[string]bool) string {
	action := first(pos)
	if allowed, ok := allow[sub]; !deny[sub][action] && (!ok || allowed[action]) {
		return ""
	}
	if action == "" {
		return sub + " (mutating command)"
	}
	return sub + " " + action + " (mutating command)"
}

func gitConfigWrites(args, pos []string) bool {
	switch first(pos) {
	case "get", "list":
		return false
	case "set", "unset", "rename-section", "remove-section", "edit":
		return true
	}
	return hasFlag(args, gitConfigWriteFlags) || len(pos) >= 2
}

func gitViolation(sub string, args []string) string {
	pos := positionals(args)
	if slices.ContainsFunc(args, func(a string) bool { return a == "--output" || strings.HasPrefix(a, "--output=") }) {
		return sub + " --output (writes a file)"
	}
	if gitDeny[sub] {
		return sub + " (mutating command)"
	}
	if found := actionViolation(sub, pos, gitDenyActions, gitAllowActions); found != "" {
		return found
	}
	switch {
	case sub == "tag" && (hasFlag(args, gitTagFlags) || len(pos) > 0 && !hasFlag(args, gitTagListFlags)):
		return "tag (creates or deletes a tag)"
	case sub == "branch" && (hasFlag(args, gitBranchFlags) ||
		len(positionals(args, gitBranchValueOptions...)) > 0 && !hasFlag(args, gitBranchListFlags)):
		return "branch (creates, renames or deletes a branch)"
	case sub == "config" && gitConfigWrites(args, pos):
		return "config (writes configuration)"
	case sub == "symbolic-ref" && (hasFlag(args, set("-d --delete")) || len(pos) >= 2):
		return "symbolic-ref (changes a ref)"
	}
	return ""
}

func jjViolation(sub string, args []string) string {
	if jjDeny[sub] {
		return sub + " (mutating command)"
	}
	return actionViolation(sub, positionals(args), jjDenyActions, jjAllowActions)
}

// ghAPIWords splits -XPOST, -X=POST, --method=POST, -fK=V and -iXPOST (-i takes no value) into two words.
func ghAPIWords(args []string) []string {
	var words []string
	for _, a := range args {
		if rest := strings.TrimLeft(strings.TrimPrefix(a, "-"), "i"); strings.HasPrefix(a, "-i") {
			if strings.HasPrefix(rest, "f") || strings.HasPrefix(rest, "F") || strings.HasPrefix(rest, "X") {
				a = "-" + rest
			}
		} else if rest, ok := strings.CutPrefix(a, "--method="); ok {
			a = "-X" + rest
		}
		if len(a) > 2 && slices.Contains([]string{"-X", "-f", "-F"}, a[:2]) {
			words = append(words, a[:2], strings.TrimLeft(a[2:], "="))
		} else {
			words = append(words, a)
		}
	}
	return words
}

func ghViolation(sub string, args []string) string {
	if sub != "api" {
		return actionViolation(sub, positionals(args, valueOptions["gh"]...), ghDenyActions, nil)
	}
	args = ghAPIWords(args)
	explicit := false
	for i := 0; i+1 < len(args); i++ {
		if args[i] == "-X" || args[i] == "--method" {
			if explicit = true; args[i+1] != "GET" {
				if args[i+1] == "" { // `-X ''`: Python reads the empty method as none
					return ""
				}
				return "api -X " + args[i+1] + " (non-GET request)"
			}
		}
	}
	if !explicit && hasFlag(args, ghAPIFieldFlags) {
		return "api (fields without -X GET make gh send POST)"
	}
	return ""
}

func hcRunHasLabel(args []string) bool {
	for i, a := range args {
		if a == "--label" && i+1 < len(args) && strings.HasPrefix(args[i+1], "sv=") || strings.HasPrefix(a, "--label=sv=") {
			return true
		}
	}
	return false
}

func hcViolation(sub string, args []string, role string, t Terminals) string {
	target := first(positionals(args))
	name, own := strings.CutPrefix(target, t.prefix)
	switch {
	case hcDeny[sub]:
		return sub + " (the supervisor never types into, attaches to or manages terminals directly)"
	case role == "chat" && !chatHCAllow[sub]:
		return sub + " (the chat session only reads terminals; requests go to sv through svctl chat-send)"
	case sub == "run" && !hcRunHasLabel(args):
		return "run without --label sv=... (start sessions only with the argv from launch-plan)"
	case t.unknown && (sub == "kill" || sub == "rm" || sub == "send"):
		return sub + " (the ## Locations of CLAUDE.md is unreadable, so its name_prefix is unknown; fix it first)"
	case (sub == "kill" || sub == "rm") && !(own && hcKillRE.MatchString(name)):
		return strings.ReplaceAll(sub+" "+target+" (only terminals named "+t.prefix+"w-NNNN, "+t.prefix+"p-NNNN or "+t.prefix+"sv-watch)", "  ", " ")
	case sub == "send" && !t.unchecked && !(own && hcSendRE.MatchString(name)) && !hcAddrRE.MatchString(target):
		p := t.prefix
		return strings.ReplaceAll("send "+target+" (only this supervisor's terminals "+p+"sv, "+p+"sv-watch, "+p+"sv-chat, "+
			p+"w-NNNN, "+p+"p-NNNN, or an address tN)", "send  (", "send (")
	case sub == "send" && hasFlag(args, set("--force")):
		return "send --force (never answer a blocked dialog for the user)"
	}
	return ""
}

func toolViolation(words []string, role string, t Terminals) string {
	for i, tok := range words {
		tool := py.Base(tok)
		if role == "chat" && stateTools[tool] {
			if sub := first(words[i+1:]); !slices.Contains(chatToolAllow, sub) {
				return tool + " " + sub + " (the chat session runs only " + strings.Join(chatToolAllow, ", ") + ")"
			}
		}
		if _, ok := valueOptions[tool]; !ok {
			continue
		}
		sub, args := splitSubcommand(tool, words[i+1:])
		if sub == "" {
			return ""
		}
		var found string
		switch tool {
		case "git":
			found = gitViolation(sub, args)
		case "jj":
			found = jjViolation(sub, args)
		case "gh":
			found = ghViolation(sub, args)
		case "hc":
			found = hcViolation(sub, args, role, t)
		}
		if found == "" {
			return ""
		}
		return tool + " " + found
	}
	return ""
}

func shellCViolations(words []string, role string, t Terminals) []string {
	for i, tok := range words {
		if !shells[py.Base(tok)] {
			continue
		}
		hasC := false
		for _, opt := range words[i+1:] {
			if !strings.HasPrefix(opt, "-") {
				if !hasC {
					return nil
				}
				return BashViolations(opt, role, t)
			}
			hasC = hasC || !strings.HasPrefix(opt, "--") && strings.Contains(opt[1:], "c")
		}
		return nil
	}
	return nil
}

// quotedSendText returns the text arguments of an `hc send` written in single quotes: literal data the shell never runs.
func quotedSendText(words []string, command string) []string {
	if len(words) == 0 || py.Base(words[0]) != "hc" {
		return nil
	}
	sub, args := splitSubcommand("hc", words[1:])
	if sub != "send" {
		return nil
	}
	pos := positionals(args)
	if len(pos) == 0 {
		return nil
	}
	for _, text := range pos[1:] {
		if !strings.Contains(command, "'"+text+"'") {
			return nil
		}
	}
	return pos[1:]
}
