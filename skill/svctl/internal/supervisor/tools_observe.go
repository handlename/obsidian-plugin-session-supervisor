package supervisor

import (
	"errors"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// observeTargets has the target fields of the fixed facts of references/observer-brief.md by purpose.
var observeTargets = map[string][]string{
	"kind": {"dirs"}, "locate": {"clone_root", "names", "owner"}, "base": {"repo", "branch"},
	"verify-git": {"worktree", "branch", "base_branch", "pr", "expected_sha"}, "verify-files": {"cwd", "files"},
	"repo-side": {"repo", "branch", "base_branch", "pr"}, "pr-state": {"repo", "branch"},
	"verify-remote": {"repo", "branch", "base_branch"}, "git-identity": {"repo"},
}

var (
	observeOptional = map[string][]string{
		"locate": {"owner"}, "base": {"branch"}, "verify-git": {"base_branch", "pr", "expected_sha"}, "repo-side": {"base_branch", "pr"},
	}
	observeLists = []string{"dirs", "names", "files"}
	observePaths = []string{"dirs", "files", "clone_root", "repo", "worktree", "cwd"}
	observeIDRE  = py.Compile(`^[Tw]-\d+$`)
	originRE     = py.Compile(`^(?:(?:https?|ssh|git)://(?:[^@/]+@)?[^/]+/|(?:[^@/:]+@)?[^/:]+:)([^/]+)/([^/]+?)(?:\.git)?/?$`)
)

const observeTimeout = 60 // seconds

type commandRunner func(Command) (Result, error)

// observeCommand keeps the messages of git and gh in English with C.UTF-8 (pr-state reads one); nothing may prompt or
// lock the worktree.
func observeCommand(argv []string, dir string) Command {
	env := append(os.Environ(), "LC_ALL=C.UTF-8", "GIT_TERMINAL_PROMPT=0", "GIT_OPTIONAL_LOCKS=0", "GH_PROMPT_DISABLED=1")
	return Command{Argv: argv, Dir: dir, Env: env, NoInput: true, Timeout: observeTimeout * time.Second}
}

// observeTarget is the target of a purpose from its `name=value` arguments; it fails on anything the purpose cannot use.
func observeTarget(purpose string, pairs []string) (*Obj, error) {
	fields, ok := observeTargets[purpose]
	if !ok {
		py.Raise("KeyError", "%s", py.Repr(purpose))
	}
	target := py.NewObject()
	for _, name := range fields {
		target.Set(name, nil)
		if slices.Contains(observeLists, name) {
			target.Set(name, []any{})
		}
	}
	for _, pair := range pairs {
		name, text, found := strings.Cut(pair, "=")
		if !found || !target.Has(name) {
			return nil, fail("--target %s: %s takes %s", py.Repr(pair), purpose, strings.Join(fields, "=..., ")+"=...")
		}
		if slices.Contains(observeLists, name) {
			value, _ := py.Decode(text)
			list, _ := value.([]any)
			if len(list) == 0 || slices.ContainsFunc(list, func(v any) bool { s, _ := v.(string); return s == "" }) {
				return nil, fail("--target %s must be a JSON array of strings", name)
			}
			target.Set(name, list)
		} else if text != "" {
			target.Set(name, text)
		}
	}
	for _, name := range fields {
		value := target.V(name)
		if !py.Truthy(value) {
			if !slices.Contains(observeOptional[purpose], name) {
				return nil, fail("%s needs --target %s=...", purpose, name)
			}
			continue
		}
		list, ok := value.([]any)
		if !ok {
			list = []any{value}
		}
		isPath := slices.Contains(observePaths, name)
		for _, v := range py.Strings(list) {
			// A leading dash would be read as an option of git or gh.
			if strings.HasPrefix(v, "-") || isPath && !strings.HasPrefix(v, "/") {
				rule := "not start with a dash"
				if isPath {
					rule = "be an absolute path"
				}
				return nil, fail("--target %s: %s must %s", name, py.Repr(v), rule)
			}
			if (name == "names" || name == "owner") && clonePartRE.Match(v) == nil {
				return nil, fail("--target %s: %s is not a repository or owner name", name, py.Repr(v))
			}
		}
	}
	return target, nil
}

// observer runs the commands of one purpose and collects the errors of those that failed.
type observer struct {
	run    commandRunner
	repo   string
	errors []any
}

// output is the stdout of a command, or nil when it failed. quiet: the failure is a fact of the purpose, not an error.
func (o *observer) output(quiet bool, dir string, argv ...string) any {
	done, err := o.run(observeCommand(argv, dir))
	command := strings.Join(argv, " ")
	switch {
	case errors.Is(err, ErrTimeout):
		o.errors = append(o.errors, fmt.Sprintf("%s: Command '%s' timed out after %d seconds", command, py.ReprList(argv), observeTimeout))
	case err != nil:
		o.errors = append(o.errors, command+": "+errorText(err))
	case done.Code == 0:
		return py.Strip(done.Stdout)
	case !quiet:
		o.errors = append(o.errors, fmt.Sprintf("%s exited with %d: %s", command, done.Code, py.Strip(done.Stderr)))
	}
	return nil
}

func (o *observer) git(argv ...string) any {
	return o.output(false, "", append([]string{"git", "-C", o.repo}, argv...)...)
}

func (o *observer) quietGit(argv ...string) any {
	return o.output(true, "", append([]string{"git", "-C", o.repo}, argv...)...)
}

func (o *observer) ghJSON(argv ...string) (any, error) {
	return decodeOutput(o.output(false, "", argv...))
}

func decodeOutput(out any) (any, error) {
	if !py.Truthy(out) {
		return nil, nil
	}
	return py.Decode(out.(string))
}

func (o *observer) branchHead(branch string) any {
	if branch == "" {
		return nil
	}
	return o.quietGit("rev-parse", "--verify", "refs/heads/"+branch)
}

func (o *observer) setCommitCount(facts *Obj, base, tip string) {
	var out any
	basis := "base"
	if base != "" {
		out = o.git("rev-list", "--count", base+".."+tip)
	} else {
		basis = "not-remotes"
		out = o.git("rev-list", "--count", tip, "--not", "--remotes")
	}
	facts.Set("commit_count", nil)
	if text, _ := out.(string); text != "" {
		n, err := strconv.Atoi(text)
		if err != nil {
			py.Raise("ValueError", "invalid literal for int() with base 10: %s", py.Repr(text))
		}
		facts.Set("commit_count", n)
	}
	facts.Set("commit_count_basis", basis)
}

// remote is the sha of the branch on origin and <owner>/<repo>; a repository without an origin has neither, which is no
// error.
func (o *observer) remote(branch string) (sha any, name string) {
	url, _ := o.quietGit("remote", "get-url", "origin").(string)
	if url == "" {
		return nil, ""
	}
	if out, _ := o.git("ls-remote", "origin", "refs/heads/"+branch).(string); out != "" {
		sha = py.Split(out)[0]
	}
	m := originRE.Match(url)
	if m == nil {
		o.errors = append(o.errors, "origin "+url+" names no <owner>/<repo>")
		return sha, ""
	}
	return sha, m.Group(1) + "/" + m.Group(2)
}

func (o *observer) webURL(name string) any {
	if name == "" {
		return nil
	}
	return o.output(false, "", "gh", "repo", "view", name, "--json", "url", "-q", ".url")
}

func (o *observer) kindOf(dir string) *Obj {
	if !pathExists(dir) {
		return py.Obj("cwd", dir, "exists", false, "kind", nil, "repo_root", nil, "has_jj", false)
	}
	root := o.output(true, "", "git", "-C", dir, "rev-parse", "--show-toplevel")
	hasJJ := false
	for p := pathText(dir); !hasJJ; p = py.Dir(p) {
		hasJJ = py.IsDir(py.Join(p, ".jj"))
		if p == py.Dir(p) || p == "" {
			break
		}
	}
	kind := "non-git"
	if py.Truthy(root) {
		kind = "git"
	} else if hasJJ {
		kind = "jj-only"
	}
	return py.Obj("cwd", dir, "exists", true, "kind", kind, "repo_root", root, "has_jj", hasJJ)
}

// localClones is the paths <root>/*/*/<name>.
func localClones(root, name string) []any {
	out := []any{}
	folders := func(dir string) []string {
		entries, _ := os.ReadDir(dir)
		var paths []string
		for _, e := range entries {
			if path := py.Join(dir, e.Name()); py.IsDir(path) {
				paths = append(paths, path)
			}
		}
		return paths
	}
	for _, host := range folders(pathText(root)) {
		for _, owner := range folders(host) {
			if path := py.Join(owner, name); pathExists(path) {
				out = append(out, path)
			}
		}
	}
	return out
}

// observeFacts gets the facts of one purpose from its fixed read-only commands. A command that fails gives null and one of
// problems; err is output that is no JSON.
func observeFacts(purpose string, target *Obj, run commandRunner) (facts *Obj, problems []any, err error) {
	o := &observer{run: run, repo: target.S("worktree"), errors: []any{}}
	if o.repo == "" {
		o.repo = target.S("repo")
	}
	facts, err = o.facts(purpose, target)
	return facts, o.errors, err
}

func (o *observer) facts(purpose string, target *Obj) (*Obj, error) {
	branch, base, pr := target.S("branch"), target.S("base_branch"), target.S("pr")
	const prFields = "url,headRefOid,state"
	facts := py.NewObject()
	switch purpose {
	case "kind":
		found := []any{}
		for _, dir := range py.Strings(target.At("dirs")) {
			found = append(found, o.kindOf(dir))
		}
		facts.Set("targets", found)
	case "locate":
		names := []any{}
		for _, name := range py.Strings(target.At("names")) {
			local, full := localClones(target.S("clone_root"), name), name
			if owner := target.S("owner"); owner != "" {
				full = owner + "/" + name
			}
			remote, err := o.ghJSON("gh", "repo", "view", full, "--json", "url,sshUrl")
			if err != nil {
				return nil, err
			}
			names = append(names, py.Obj("name", name, "local", local, "remote", remote))
		}
		facts.Set("git_protocol", py.Or(o.output(false, "", "gh", "config", "get", "git_protocol"), nil))
		facts.Set("names", names)
	case "base":
		facts.Set("base_branch", o.quietGit("symbolic-ref", "--short", "refs/remotes/origin/HEAD"))
		facts.Set("branch_head", o.branchHead(branch))
	case "verify-git":
		status := o.git("status", "--porcelain")
		sha, name := o.remote(branch)
		facts.Set("porcelain_empty", nil)
		if status != nil {
			facts.Set("porcelain_empty", status == "")
		}
		facts.Set("head", o.git("rev-parse", "HEAD"))
		facts.Set("expected_sha", target.V("expected_sha"))
		o.setCommitCount(facts, base, "HEAD")
		facts.Set("remote_sha", sha)
		facts.Set("pr", nil)
		if pr != "" {
			found, err := o.ghJSON("gh", "pr", "view", pr, "--json", prFields)
			if err != nil {
				return nil, err
			}
			facts.Set("pr", found)
		}
		facts.Set("web_url", o.webURL(name))
	case "verify-files":
		exist := py.NewObject()
		for _, file := range py.Strings(target.At("files")) {
			exist.Set(file, pathExists(file))
		}
		facts.Set("files_exist", exist)
	case "repo-side":
		head := o.branchHead(branch)
		sha, name := o.remote(branch)
		facts.Update(py.Obj("branch_exists", head != nil, "branch_head", head, "commit_count", nil, "commit_count_basis", nil))
		if py.Truthy(head) {
			o.setCommitCount(facts, base, branch)
		}
		facts.Set("remote_sha", sha)
		found, err := o.pullRequest(pr, name, branch, prFields)
		if err != nil {
			return nil, err
		}
		facts.Set("pr", found)
		facts.Set("web_url", o.webURL(name))
	case "pr-state":
		out := o.output(false, o.repo, "gh", "pr", "view", branch, "--json", "state,url,headRefName")
		value, err := decodeOutput(py.Or(out, "{}"))
		if err != nil {
			return nil, err
		}
		// Only this message means that there is no PR: any other failure must not look like one.
		none := !py.Truthy(value) && slices.ContainsFunc(o.errors, func(e any) bool {
			return strings.Contains(e.(string), "no pull requests found")
		})
		if none {
			o.errors = o.errors[:len(o.errors)-1]
		}
		found := py.Dict(value)
		facts.Update(py.Obj("ok", found.Len() > 0 || none, "state", found.V("state"), "url", found.V("url"),
			"head_ref_name", found.V("headRefName")))
	case "verify-remote":
		sha, name := o.remote(branch)
		facts.Update(py.Obj("remote_sha", sha, "ahead_by", nil, "files", nil))
		if name == "" || !py.Truthy(sha) {
			break
		}
		value, err := o.ghJSON("gh", "api", fmt.Sprintf("repos/%s/compare/%s...%s", name, strings.TrimPrefix(base, "origin/"), branch))
		if err != nil {
			return nil, err
		}
		found := py.Dict(py.Or(value, py.NewObject()))
		facts.Set("ahead_by", found.V("ahead_by"))
		if found.Has("files") {
			files := []any{}
			for _, file := range objects(py.Items(found.V("files"))) {
				files = append(files, file.At("filename"))
			}
			facts.Set("files", files)
		}
	default:
		facts.Set("name", py.Or(o.git("config", "user.name"), nil))
		facts.Set("email", py.Or(o.git("config", "user.email"), nil))
	}
	return facts, nil
}

// pullRequest is the given PR, or without one the last PR of the branch.
func (o *observer) pullRequest(pr, name, branch, fields string) (any, error) {
	if pr != "" {
		return o.ghJSON("gh", "pr", "view", pr, "--json", fields)
	}
	if name == "" {
		return nil, nil
	}
	found, err := o.ghJSON("gh", "pr", "list", "--repo", name, "--head", branch, "--state", "all", "--json", fields, "--limit", "1")
	if err != nil || !py.Truthy(found) {
		return nil, err
	}
	if _, ok := found.(*Obj); ok {
		py.Raise("KeyError", "0")
	}
	return py.Items(found)[0], nil
}

// cmdObserve runs the fixed read-only commands of one purpose, writes the result file, and prints it.
func cmdObserve(a args.Values) (int, error) {
	purpose, id := a.S("purpose"), a.S("id")
	if observeIDRE.Match(id) == nil {
		return 0, fail("--id %s must be a worker or task id", py.Repr(id))
	}
	if _, err := readState(a.S("state")); err != nil {
		return 0, err
	}
	target, err := observeTarget(purpose, a.List("target"))
	if err != nil {
		return 0, err
	}
	facts, problems, err := observeFacts(purpose, target, Run)
	if err != nil {
		return 0, err
	}
	result := py.Obj("purpose", purpose)
	if purpose != "kind" {
		result.Set("target", target)
	}
	result.Update(facts)
	result.Set("observed_at", nowText())
	result.Set("errors", problems)
	folder := py.Join(supervisorDir(a.S("state")), ".supervisor/observations")
	if err := makeDirs(folder); err != nil {
		return 0, err
	}
	if err := writeAtomic(py.Join(folder, purpose+"-"+id+".json"), jsonLine(result)+"\n"); err != nil {
		return 0, err
	}
	printJSON(result)
	return 0, nil
}
