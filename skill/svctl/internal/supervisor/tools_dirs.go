package supervisor

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const cloneTimeout = 300 // seconds

var (
	workNameRE     = py.Compile(`^T-\d{4,}-[a-z0-9-]{1,40}$`)
	projectNameRE  = py.Compile(`^P-\d{4,}-[a-z0-9-]{1,40}$`)
	worktreeSlugRE = py.Compile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$`)
	// Config files at a worktree's root that mise refuses until trusted (its trust is per path, so every new worktree
	// needs it again, for example for a .mise.local.toml copied from the main clone by a post-checkout hook).
	miseConfigNames = []string{".mise.local.toml", "mise.local.toml", ".mise.toml", "mise.toml", ".config/mise.toml",
		".config/mise/config.toml", ".mise/config.toml"}
)

// gitOutput is the output of a command; ok is false when it failed.
func gitOutput(argv ...string) (out string, ok bool, err error) {
	done, err := run1(argv...)
	if err != nil || done.Code != 0 {
		return "", false, err
	}
	return py.Strip(done.Stdout), true, nil
}

// gitRun is the output of a command that must not fail.
func gitRun(argv ...string) (string, error) {
	done, err := run1(argv...)
	if err != nil {
		return "", err
	}
	if done.Code != 0 {
		return "", fail("%s exited with %d: %s", strings.Join(argv, " "), done.Code, py.Strip(done.Stderr))
	}
	return py.Strip(done.Stdout), nil
}

// locationsFor returns the resolved roots by key and the supervisor directory, after the checks every prepare-dir mode
// shares.
func locationsFor(claudeMDPath string) (roots map[string]string, dir string, err error) {
	dir = supervisorDir(claudeMDPath)
	text, err := claudeMDText(claudeMDPath)
	if err != nil {
		return nil, "", err
	}
	values, errs := parseLocations(text)
	if len(errs) > 0 {
		return nil, "", failLines(errs)
	}
	defaults := defaultLocations(dir)
	roots = map[string]string{}
	for _, key := range locationKeys {
		value, ok := values[key]
		if !ok {
			value = defaults[key]
		}
		roots[key] = locations.Real(value)
		if locations.Under(roots[key], dir) {
			errs = append(errs, fmt.Sprintf("%s %s is inside the supervisor directory; workers would inherit its CLAUDE.md", key, roots[key]))
		}
	}
	if insideGit(roots["work_root"]) {
		errs = append(errs, fmt.Sprintf("work_root %s is inside a git repository", roots["work_root"]))
	}
	for _, pair := range [][2]string{{"clone_root", "work_root"}, {"clone_root", "worktree_root"}, {"work_root", "worktree_root"}} {
		if x, y := roots[pair[0]], roots[pair[1]]; cwdsOverlap(x, y) {
			errs = append(errs, fmt.Sprintf("%s %s and %s %s are nested", pair[0], x, pair[1], y))
		}
	}
	if len(errs) > 0 {
		return nil, "", failLines(errs)
	}
	return roots, dir, nil
}

// checkDest resolves symlinks on both sides, so that a symlinked destination cannot lead outside the root.
func checkDest(dest, root, dir string) error {
	if !locations.Under(dest, root) || locations.Under(dest, dir) {
		return fail("%s resolves outside %s", dest, root)
	}
	return nil
}

func reprOrNone(s string, ok bool) string {
	if !ok {
		return "None"
	}
	return py.Repr(s)
}

func clone(url, root, dir string) (int, error) {
	parts := cloneURLParts(url)
	if parts == nil {
		return 0, fail("--clone %s must be https://<host>/<owner>/<repo> or git@<host>:<owner>/<repo> with plain names", py.Repr(url))
	}
	dest := root
	for _, part := range parts {
		dest = py.Join(dest, part)
	}
	if err := checkDest(dest, root, dir); err != nil {
		return 0, err
	}
	if py.Exists(py.Join(dest, ".git")) {
		origin, ok, err := gitOutput("git", "-C", dest, "remote", "get-url", "origin")
		if err != nil {
			return 0, err
		}
		if found := cloneURLParts(origin); found == nil || strings.ToLower(strings.Join(found, "/")) != strings.ToLower(strings.Join(parts, "/")) {
			return 0, fail("%s already exists with origin %s, which is not %s", dest, reprOrNone(origin, ok), url)
		}
		if _, ok, err := gitOutput("git", "-C", dest, "rev-parse", "--verify", "HEAD"); err != nil {
			return 0, err
		} else if !ok {
			return 0, fail("%s has no HEAD (an interrupted clone?); ask the user whether to delete it, then rerun", dest)
		}
		fmt.Fprintf(Stdout, "exists: %s\n", dest)
		return 0, nil
	}
	existed := py.Exists(dest)
	if existed {
		var entries []os.DirEntry
		if py.IsDir(dest) {
			var err error
			if entries, err = os.ReadDir(dest); err != nil {
				return 0, err
			}
		}
		if !py.IsDir(dest) || len(entries) > 0 {
			return 0, fail("%s exists and is neither an empty directory nor a clone of %s", dest, url)
		}
	}
	// Never wait for a password or a host-key prompt; the user's own ssh command is kept.
	ssh := os.Getenv("GIT_SSH_COMMAND")
	if ssh == "" {
		var err error
		if ssh, _, err = gitOutput("git", "config", "--get", "core.sshCommand"); err != nil {
			return 0, err
		}
	}
	if ssh == "" {
		ssh = "ssh"
	}
	env := append(os.Environ(), "GIT_TERMINAL_PROMPT=0", "GIT_SSH_COMMAND="+ssh+" -o BatchMode=yes")
	done, err := Run(Command{Argv: []string{"git", "clone", "--", url, dest}, Env: env, Timeout: cloneTimeout * time.Second})
	switch {
	case errors.Is(err, ErrTimeout):
		err = fail("git clone timed out after %d seconds", cloneTimeout)
	case err != nil:
		return 0, err
	case done.Code != 0:
		err = fail("git clone exited with %d: %s", done.Code, py.Strip(done.Stderr))
	}
	if err != nil {
		if info, err := os.Lstat(dest); !existed && err == nil && info.IsDir() {
			os.RemoveAll(dest)
		}
		return 0, err
	}
	fmt.Fprintf(Stdout, "cloned: %s\n", dest)
	return 0, nil
}

// cmdPrepareDir does the only write outside the supervisor directory, so it keeps itself to the `## Locations` roots.
func cmdPrepareDir(a args.Values) (int, error) {
	roots, dir, err := locationsFor(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	switch {
	case a.Flag("show"):
		text, err := claudeMDText(a.S("claude-md"))
		if err != nil {
			return 0, err
		}
		values, _ := parseLocations(text)
		for _, key := range locationKeys {
			mark := " (default)"
			if _, ok := values[key]; ok {
				mark = ""
			}
			fmt.Fprintf(Stdout, "%s: %s%s\n", key, roots[key], mark)
		}
		return 0, nil
	case a.Given("clone"):
		return clone(a.S("clone"), roots["clone_root"], dir)
	case a.Given("project"):
		return prepareProjectDir(a.S("project"), roots["work_root"], dir)
	}
	if workNameRE.Match(a.S("work")) == nil {
		return 0, fail("--work %s must match T-<number>-<slug> (lowercase letters, digits and '-', up to 40 characters)", py.Repr(a.S("work")))
	}
	dest := py.Join(roots["work_root"], a.S("work"))
	if err := checkDest(dest, roots["work_root"], dir); err != nil {
		return 0, err
	}
	return 0, prepareDir(dest)
}

func prepareDir(dest string) error {
	status := "created"
	if py.IsDir(dest) {
		status = "exists"
	}
	if err := makeDirs(dest); err != nil {
		return err
	}
	fmt.Fprintf(Stdout, "%s: %s\n", status, dest)
	return nil
}

func prepareProjectDir(name, root, dir string) (int, error) {
	if projectNameRE.Match(name) == nil {
		return 0, fail("--project %s must match P-<number>-<slug> (lowercase letters, digits and '-', up to 40 characters)", py.Repr(name))
	}
	dest := py.Join(root, name)
	if err := checkDest(dest, root, dir); err != nil {
		return 0, err
	}
	settingsPath := py.Join(dest, ".claude/settings.json")
	settings, err := readSettings(settingsPath, []string{"PreToolUse"}, "prepare-dir")
	if err != nil {
		return 0, err
	}
	if err := prepareDir(dest); err != nil {
		return 0, err
	}
	command := guardHookCommand(py.Join(dir, ".supervisor/"+stateTool), dest, "manager")
	status, err := installHooks(settingsPath, settings, []hook{{"PreToolUse", guardMatcher, command}}, py.NewObject())
	if err != nil {
		return 0, err
	}
	fmt.Fprintf(Stdout, "%s: %s\n", status, settingsPath)
	return 0, nil
}

// cmdPrepareWorktree does, besides prepare-dir, the only write outside the supervisor directory: a worktree under
// worktree_root.
func cmdPrepareWorktree(a args.Values) (int, error) {
	roots, dir, err := locationsFor(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	root, branch, base := roots["worktree_root"], a.S("branch"), a.S("base")
	repo, ok, err := gitOutput("git", "-C", locations.Real(a.S("repo")), "rev-parse", "--show-toplevel")
	if err != nil {
		return 0, err
	}
	if !ok {
		return 0, fail("--repo %s is not a git repository", a.S("repo"))
	}
	if _, ok, err := gitOutput("git", "check-ref-format", "--branch", branch); err != nil {
		return 0, err
	} else if !ok {
		return 0, fail("--branch %s is not a valid branch name", py.Repr(branch))
	}
	slug := a.S("slug")
	if slug == "" {
		slug = py.Base(branch)
	}
	if worktreeSlugRE.Match(slug) == nil {
		return 0, fail("slug %s must be letters, digits, '.', '_' or '-', up to 60 characters", py.Repr(slug))
	}
	dest := py.Join(py.Join(root, py.Base(repo)), slug)
	if err := checkDest(dest, root, dir); err != nil {
		return 0, err
	}
	common, err := gitRun("git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil {
		return 0, err
	}
	status := "created"
	if py.Exists(dest) {
		status = "exists"
		destCommon, ok, err := gitOutput("git", "-C", dest, "rev-parse", "--path-format=absolute", "--git-common-dir")
		if err != nil {
			return 0, err
		}
		destBranch, onBranch, err := gitOutput("git", "-C", dest, "symbolic-ref", "--short", "HEAD")
		if err != nil {
			return 0, err
		}
		if !ok || locations.Real(destCommon) != locations.Real(common) || !onBranch || destBranch != branch {
			return 0, fail("%s exists and is not a worktree of %s on %s", dest, repo, branch)
		}
	} else {
		if err := makeDirs(py.Dir(dest)); err != nil {
			return 0, err
		}
		if _, err := gitRun("git", "-C", repo, "worktree", "add", "-b", branch, dest, base); err != nil {
			return 0, err
		}
	}
	head, err := gitRun("git", "-C", dest, "rev-parse", "HEAD")
	if err != nil {
		return 0, err
	}
	trusted, untrusted, err := miseTrust(dest)
	if err != nil {
		return 0, err
	}
	out := py.Obj("status", status, "path", dest, "repo", repo, "branch", branch, "base", base, "head", head,
		"mise_trusted", py.List(trusted), "mise_untrusted", py.List(untrusted))
	fmt.Fprintln(Stdout, py.Encode(out, py.Default))
	return 0, nil
}

// miseTrust trusts the mise config files at the worktree root only (not its parents).
func miseTrust(dest string) (trusted, untrusted []string, err error) {
	var found []string
	for _, name := range miseConfigNames {
		if path := py.Join(dest, name); py.IsFile(path) {
			found = append(found, path)
		}
	}
	if found == nil {
		return nil, nil, nil
	}
	mise, err := exec.LookPath("mise")
	if err != nil {
		fmt.Fprintf(Stderr, "warning: mise is not on PATH; could not trust %s\n", strings.Join(found, ", "))
		return nil, found, nil
	}
	for _, path := range found {
		done, err := run1(mise, "trust", "--quiet", path)
		if err != nil {
			return nil, nil, err
		}
		if done.Code == 0 {
			trusted = append(trusted, path)
			continue
		}
		untrusted = append(untrusted, path)
		fmt.Fprintf(Stderr, "warning: mise trust %s exited with %d: %s\n", path, done.Code, py.Strip(done.Stderr))
	}
	return trusted, untrusted, nil
}

func cmdRemoveWorktree(a args.Values) (int, error) {
	roots, _, err := locationsFor(a.S("claude-md"))
	if err != nil {
		return 0, err
	}
	root, path := roots["worktree_root"], locations.Real(a.S("path"))
	if !locations.Under(path, root) || path == root {
		return 0, fail("%s is not under worktree_root %s", path, root)
	}
	top, ok, err := gitOutput("git", "-C", path, "rev-parse", "--show-toplevel")
	if err != nil {
		return 0, err
	}
	if !ok || locations.Real(top) != path {
		return 0, fail("%s is not the top of a git worktree", path)
	}
	changes, err := gitRun("git", "-C", path, "status", "--porcelain")
	if err != nil {
		return 0, err
	}
	if changes != "" {
		return 0, fail("%s has uncommitted changes; leave it for the user", path)
	}
	branch, onBranch, err := gitOutput("git", "-C", path, "symbolic-ref", "--short", "HEAD")
	if err != nil {
		return 0, err
	}
	common, err := gitRun("git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil {
		return 0, err
	}
	if _, err := gitRun("git", "-C", py.Dir(common), "worktree", "remove", path); err != nil {
		return 0, err
	}
	out := py.Obj("status", "removed", "path", path, "branch", nil)
	if onBranch {
		out.Set("branch", branch)
	}
	fmt.Fprintln(Stdout, py.Encode(out, py.Default))
	return 0, nil
}
