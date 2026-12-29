package supervisor

import (
	"bytes"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func isPage(path string) bool {
	lower := strings.ToLower(path)
	return slices.ContainsFunc(pageExts, func(ext string) bool { return strings.HasSuffix(lower, ext) })
}

// attachNameError is why a file name cannot be embedded as `![[...]]`, or "".
func attachNameError(name string) string {
	_, ext := splitExt(name)
	if ext = strings.ToLower(ext); !slices.Contains(imageExts, ext) && !slices.Contains(pageExts, ext) {
		return fmt.Sprintf("not an image Obsidian embeds (%s) nor an explainer page (%s)", strings.Join(imageExts, ", "), strings.Join(pageExts, ", "))
	}
	if strings.HasPrefix(name, ".") || wikiLinkBadRE.Test(name) {
		return `the name must not start with '.' or contain [ ] | # ^ < > % \ : or control characters`
	}
	return ""
}

// attachImage copies the image src into folder (created when missing). A file of the same name and content is reused; one
// of the same name and other content keeps its place and the copy gets `-2`, `-3`, ...
func attachImage(src, folder string) (status, dest string, err error) {
	stem, ext := splitExt(py.Base(src))
	data, err := os.ReadFile(src)
	if err != nil {
		return "", "", err
	}
	if err := makeDirs(folder); err != nil {
		return "", "", err
	}
	for n := 1; n < 1000; n++ {
		number := ""
		if n > 1 {
			number = fmt.Sprintf("-%d", n)
		}
		dest := py.Join(folder, stem+number+ext)
		if !py.Exists(dest) {
			return "created", dest, os.WriteFile(dest, data, 0o666)
		}
		old, err := os.ReadFile(dest)
		if err != nil {
			return "", "", err
		}
		if bytes.Equal(old, data) {
			return "exists", dest, nil
		}
	}
	return "", "", fail("too many files named %s%s in %s", stem, ext, folder)
}

// pluginFolder is the folder the plugin's settings give for root (`attachments` or `explainers` of its data.json), or ""
// when unset.
func pluginFolder(vault, root, key string) (string, error) {
	path := py.Join(vault, pluginData)
	text, err := py.ReadText(path)
	if errors.Is(err, fs.ErrNotExist) {
		return "", nil
	}
	var data any
	if err == nil {
		data, err = py.Decode(text)
	}
	if err != nil {
		return "", fail("%s: %s", path, errorText(err))
	}
	settings, _ := data.(*Obj)
	value := settings.O(key).V(root)
	if value == nil || value == "" {
		return "", nil
	}
	folder, ok := value.(string)
	if !ok || !vaultRelative(folder) {
		return "", fail("%s: %s of root %s must be a path relative to the vault without '..', got %s", path, key, py.Repr(root), py.ReprV(value))
	}
	return folder, nil
}

// attachError is why src may not be attached, or "". allowed is the resolved folder it has to lie in.
func attachError(src, allowed string) (string, error) {
	if !strings.HasPrefix(py.RealPath(src), allowed) {
		return "not inside " + allowed, nil
	}
	if !py.IsFile(src) {
		return "not a file", nil
	}
	if problem := attachNameError(py.Base(src)); problem != "" || !strings.HasSuffix(strings.ToLower(src), ".md") {
		return problem, nil
	}
	data, err := os.ReadFile(src)
	if err == nil && bytes.HasPrefix(bytes.TrimPrefix(data, []byte("\xef\xbb\xbf")), []byte("---")) {
		return "an explainer page must not start with frontmatter: it could be read as a task note", nil
	}
	return "", err
}

func cmdAttach(a args.Values) (int, error) {
	dir, uid, files := supervisorDir(a.S("state")), a.S("uid"), a.List("file")
	_, _, uids, err := vaultIndex(a.S("state"))
	if err != nil {
		return 0, err
	}
	vault, _, _, err := vaultLocations(dir)
	if err != nil {
		return 0, err
	}
	if !uids.Has(uid) || strings.ContainsAny(uid, `/\`) || uid == "." || uid == ".." {
		return 0, fail("no note with uid %s in %s", py.Repr(uid), vault)
	}
	values, err := dirLocations(dir)
	if err != nil {
		return 0, err
	}
	_, root, _, err := notesRoot(dir)
	if err != nil {
		return 0, err
	}
	attachments, err := pluginFolder(vault, root, "attachments")
	if err != nil {
		return 0, err
	}
	if attachments == "" {
		attachments = attachmentsDir
		if value, ok := values["attachments"]; ok {
			attachments = value
		}
	}
	explainers := ""
	if slices.ContainsFunc(files, isPage) {
		if explainers, err = pluginFolder(vault, root, "explainers"); err != nil {
			return 0, err
		}
	}
	if explainers == "" {
		explainers = attachments
	}
	if workerIDRE.FullMatch(a.S("worker")) == nil {
		return 0, fail("--worker must be a worker id w-NNNN, got %s", py.Repr(a.S("worker")))
	}
	allowed := py.RealPath(figuresDir(dir, a.S("worker"))) + "/"
	var errs []string
	for _, src := range files {
		problem, err := attachError(src, allowed)
		if err != nil {
			return 0, err
		}
		if problem != "" {
			errs = append(errs, src+": "+problem)
		}
	}
	if errs != nil {
		return 0, failLines(errs)
	}
	results := []any{}
	for _, src := range files {
		folder, key, mark := attachments+"/"+uid, "embed", "!"
		if isPage(src) {
			folder, key, mark = explainers+"/"+uid, "link", ""
		}
		status, dest, err := attachImage(src, py.Join(vault, folder))
		if err != nil {
			return 0, err
		}
		rel := folder + "/" + py.Base(dest)
		results = append(results, py.Obj("file", src, "status", status, "path", rel, key, mark+"[["+rel+"]]"))
	}
	printJSON(results)
	return 0, nil
}
