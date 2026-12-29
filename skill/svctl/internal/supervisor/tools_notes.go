package supervisor

import (
	"fmt"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var wikilinkRE = py.Compile(`\[\[([^\]|#^]+)[^\]]*\]\]`)

// resolveWikilinks lists the [[...]] links in text as {link, path}, in order and without repeats: path is the absolute
// path of the vault file the link resolves to (by its path from the vault root, else the file of that name nearest the
// root, as Obsidian picks it), or nil.
func resolveWikilinks(vault, text string) []any {
	var links []string
	for _, m := range wikilinkRE.FindAll(text) {
		if link := py.Strip(m.Group(1)); !slices.Contains(links, link) {
			links = append(links, link)
		}
	}
	out := []any{}
	if links == nil {
		return out
	}
	files := vaultFiles(vault, "")
	for _, link := range links {
		want := []string{link, link + ".md"}
		hit := ""
		for _, file := range files {
			if slices.Contains(want, py.Base(file)) && (hit == "" || nearer(file, hit)) {
				hit = file
			}
		}
		for _, file := range want {
			if slices.Contains(files, file) {
				hit = file
				break
			}
		}
		found := py.Obj("link", link, "path", nil)
		if hit != "" {
			found.Set("path", py.Join(vault, hit))
		}
		out = append(out, found)
	}
	return out
}

func nearer(a, b string) bool {
	x, y := strings.Count(a, "/"), strings.Count(b, "/")
	return x < y || x == y && a < b
}

// vaultFiles is the files under vault/rel, relative to vault, without those in hidden folders. It does not go into
// symlinked folders.
func vaultFiles(vault, rel string) []string {
	entries, _ := os.ReadDir(py.Join(vault, rel))
	var files []string
	for _, e := range entries {
		path := py.Join(rel, e.Name())
		switch {
		case !py.IsDir(py.Join(vault, path)):
			files = append(files, path)
		case e.IsDir() && !strings.HasPrefix(e.Name(), "."):
			files = append(files, vaultFiles(vault, path)...)
		}
	}
	return files
}

func cmdNoteShow(a args.Values) (int, error) {
	uid, full := a.S("uid"), a.Flag("full")
	notes, texts, uids, err := vaultIndex(a.S("state"))
	if err != nil {
		return 0, err
	}
	if !uids.Has(uid) {
		return 0, fail("note %s not found in %s", uid, notes)
	}
	rel := uids.L(uid)[0].(string)
	props, body, problems := parseFrontmatter(texts.S(rel))
	sections := parseSections(body)
	actions := objects(parseUserActions(sections.S(uaSection)))
	items, artifactProblems := parseArtifacts(sections.S(artSection))

	out := py.Obj("uid", uid, "path", rel, "abs_path", py.Join(notes, rel), "props", props,
		"frontmatter_errors", py.List(problems), "sections", sections)
	if !full {
		var log []string
		for _, line := range strings.Split(sections.S(logSection), "\n") {
			if py.Strip(line) != "" {
				log = append(log, line)
			}
		}
		shown := sections.Copy()
		for _, name := range []string{uaSection, artSection, stSection} {
			shown.Del(name)
		}
		out.Set("sections", shown)
		if log != nil {
			shown.Set(logSection, strings.Join(log[max(0, len(log)-noteShowLogLines):], "\n"))
			out.Set("log_lines", len(log))
		}
	}
	shownActions, requests := []any{}, []any{}
	for _, ua := range actions {
		if full {
			shownActions = append(shownActions, uaSummary(ua))
		} else {
			shownActions = append(shownActions, uaBrief(ua))
		}
		if py.Equal(ua.At("kind"), "req") && uaOpen(ua) {
			requests = append(requests, uaSummary(ua))
		}
	}
	vault, _, _, err := vaultLocations(supervisorDir(a.S("state")))
	if err != nil {
		return 0, err
	}
	var related []string
	for _, name := range relatedSections {
		related = append(related, sections.S(name))
	}
	request := requestText(sections.V(overviewSection))
	out.Update(py.Obj("request", request, "lang", noteLang(request), "user_actions", shownActions, "requests", requests,
		"subtasks", emptyIfNil(parseSubtasks(sections.S(stSection))), "artifacts", emptyIfNil(items),
		"artifact_problems", py.List(artifactProblems), "related", resolveWikilinks(vault, strings.Join(related, "\n"))))
	printJSON(out)
	return 0, nil
}

func cmdNewNote(a args.Values) (int, error) {
	state, err := readState(a.S("state"))
	if err != nil {
		return 0, err
	}
	_, _, uids, err := vaultIndex(a.S("state"))
	if err != nil {
		return 0, err
	}
	taken := map[string]bool{}
	for _, uid := range uids.Keys() {
		taken[uid] = true
	}
	for _, key := range []string{"tasks", "projects", "history"} {
		for _, item := range objects(state.L(key)) {
			taken[item.S("uid")] = true
		}
	}
	count := a.Int("count")
	if count < 1 {
		return 0, fail("--count must be 1 or more")
	}
	notes := []any{}
	for t := Now(); len(notes) < count; t = t.Add(time.Second) {
		if uid := t.Format("20060102_150405"); !taken[uid] {
			notes = append(notes, py.Obj("uid", uid, "path", newNotePath(uid), "kind", a.S("kind")))
		}
	}
	var out any = notes
	if count == 1 {
		out = notes[0]
	}
	fmt.Fprintln(Stdout, py.Encode(out, py.Default))
	return 0, nil
}

// templateErrors is what a task / project note template lacks for notes made from it to be picked up
// (references/setup.md, Vault interview).
func templateErrors(text, kind string) []string {
	props, body, problems := parseFrontmatter(text)
	var errs []string
	for _, problem := range problems {
		errs = append(errs, "frontmatter: "+problem)
	}
	tags, ok := props.V("tags").([]any)
	if !ok {
		tags = []any{props.V("tags")}
	}
	var missing []string
	for _, tag := range noteTags[kind] {
		if !py.In(tag, tags...) {
			missing = append(missing, tag)
		}
	}
	if missing != nil {
		errs = append(errs, fmt.Sprintf("tags must include %s; missing %s", py.ReprList(noteTags[kind]), py.ReprList(missing)))
	}
	if kind == "task" && py.In("project", tags...) {
		errs = append(errs, "a task template must not have the project tag")
	}
	if kind == "task" && py.In("task", tags...) {
		errs = append(errs, "a task template must not have the task tag (daily notes would list supervised tasks)")
	}
	for _, want := range [][2]string{{"status", "backlog"}, {"assignee", "user"}} {
		if value := props.V(want[0]); !py.Equal(value, want[1]) {
			errs = append(errs, fmt.Sprintf("%s must be %s, got %s", want[0], want[1], py.ReprV(value)))
		}
	}
	if !props.Has("summary") {
		errs = append(errs, "the frontmatter must have the summary prop (empty)")
	}
	sections := parseSections(body)
	if !sections.Has(overviewSection) {
		errs = append(errs, "the body must have a '## 概要' section")
	}
	if kind == "project" && !strings.Contains(body, projectTasksSection()) {
		errs = append(errs, "a project template must have the '## タスク' kanban of its tasks exactly as in the notes state_tool creates")
	}
	// Notes made from the template and by commit keep their sections in the same order.
	var want, found []string
	for _, name := range slices.Insert(slices.Clone(noteSections), 1, tasksSection) {
		if sections.Has(name) {
			want = append(want, name)
		}
	}
	for _, name := range sections.Keys() {
		if slices.Contains(want, name) {
			found = append(found, name)
		}
	}
	if !slices.Equal(found, want) {
		errs = append(errs, fmt.Sprintf("sections must follow the order %s; got %s", py.ReprList(want), py.ReprList(found)))
	}
	return errs
}

// outdatedTemplates reports the supervised note templates in folder that differ from the notes commit creates.
func outdatedTemplates(folder string) ([]reported, error) {
	var out []reported
	for _, path := range markdownFiles(folder) {
		text, err := py.ReadText(path)
		if err != nil {
			return nil, err
		}
		props, _, _ := parseFrontmatter(text)
		kind, ok := noteKind(props).(string)
		if !ok {
			continue
		}
		if errs := templateErrors(text, kind); len(errs) > 0 {
			out = append(out, reported{"outdated", fmt.Sprintf("%s (%s)", path, strings.Join(errs, "; "))})
		}
	}
	return out, nil
}

func cmdCheckTemplate(a args.Values) (int, error) {
	text, err := py.ReadText(pathText(a.S("file")))
	if err != nil {
		return 0, err
	}
	if errs := templateErrors(text, a.S("kind")); len(errs) > 0 {
		return 0, failLines(errs)
	}
	fmt.Fprintf(Stdout, "ok: %s template %s\n", a.S("kind"), a.S("file"))
	return 0, nil
}
