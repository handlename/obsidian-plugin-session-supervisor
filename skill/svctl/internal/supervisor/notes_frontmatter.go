package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	noteStatuses = []string{"backlog", "in progress", "waiting", "pending", "done", "archived"}
	assignees    = []string{"user", "agent"}
	noteKeys     = []string{"uid", "title", "para", "aliases", "created_at", "archived_at", "tags", "start_date", "due_date",
		"pending_until", "started_at", "completed_at", "agent_cost", "agent_cost_estimated", "status", "assignee",
		"waiting_for", "summary", "subtasks", "task_id", "project_id", "parent", "proposed_by", "follows"}
	noteRawKeys = []string{"created_at", "archived_at"}

	fmKeyRE  = py.Compile(`^([A-Za-z_][\w-]*):(?:[ \t]+(.*?))?[ \t]*$`)
	fmItemRE = py.Compile(`^[ \t]*-(?:[ \t]+(.*?))?[ \t]*$`)

	cloneURLREs = []*py.RE{
		py.Compile(`^https://([^/]+)/([^/]+)/([^/]+?)(?:\.git)?/?$`),
		py.Compile(`^git@([^:/]+):([^/]+)/([^/]+?)(?:\.git)?$`),
	}
	clonePartRE = py.Compile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)
)

const supervisedTag = "supervised"

// A project note also carries `task` so that daily notes listing `task` notes show the project, not its tasks.
var noteTags = map[string][]string{"task": {supervisedTag}, "project": {supervisedTag, "project", "task"}}

var tight = py.Format{Item: ",", Key: ":"}

// cloneURLParts is the host, owner, and repo of an https or scp-style ssh clone url whose parts are plain names, else nil.
func cloneURLParts(url string) []string {
	for _, re := range cloneURLREs {
		if m := re.Match(url); m != nil {
			parts := []string{m.Group(1), m.Group(2), m.Group(3)}
			if !slices.ContainsFunc(parts, func(p string) bool { return clonePartRE.Match(p) == nil }) {
				return parts
			}
		}
	}
	return nil
}

// fmScalar is one frontmatter value; problem is "" when it is valid. Unquoted scalars other than null and booleans stay
// strings.
func fmScalar(raw string) (value any, problem string) {
	switch raw {
	case "", "null", "Null", "NULL", "~":
		return nil, ""
	case "true", "false":
		return raw == "true", ""
	}
	unsupported := "unsupported value " + py.Repr(raw)
	switch raw[0] {
	case '"':
		value, err := py.Decode(raw)
		if err != nil {
			return nil, "invalid quoted value " + py.Repr(raw)
		}
		return value, ""
	case '\'':
		if len(raw) < 2 || raw[len(raw)-1] != '\'' {
			return nil, "invalid quoted value " + py.Repr(raw)
		}
		return strings.ReplaceAll(raw[1:len(raw)-1], "''", "'"), ""
	case '[':
		if value, err := py.Decode(raw); err == nil {
			return value, ""
		}
		if raw[len(raw)-1] != ']' || strings.Contains(raw[1:len(raw)-1], "[") {
			return nil, unsupported
		}
		items := []any{}
		for _, part := range strings.Split(raw[1:len(raw)-1], ",") {
			if part = py.Strip(part); part == "" {
				continue
			}
			item, bad := fmScalar(part)
			if bad != "" && problem == "" {
				problem = bad
			}
			items = append(items, item)
		}
		if problem != "" {
			return nil, problem
		}
		return items, ""
	case '{', '|', '>', '&', '*', '!':
		return nil, unsupported
	}
	return raw, ""
}

// fmEntry is one property on the lines from start to before end, so a block list's `  - x` lines belong to its key.
type fmEntry struct {
	key        string
	start, end int
	value      any
}

// frontmatter is what splitFrontmatter reads; end is -1 when the closing `---` is missing.
type frontmatter struct {
	lines   []string
	end     int
	entries []fmEntry
	errors  []string
}

// splitFrontmatter reads a line-oriented subset of YAML; it gives nil when the text does not start with `---`.
func splitFrontmatter(text string) *frontmatter {
	// Not SplitLines: it also splits at U+2028, U+0085 and others, which a YAML value may contain.
	fm := &frontmatter{lines: strings.SplitAfter(text, "\n"), end: -1}
	lines := fm.lines
	if strings.TrimRight(lines[0], "\r\n") != "---" {
		return nil
	}
	for i := 1; i < len(lines) && fm.end < 0; i++ {
		if py.RStrip(lines[i]) == "---" {
			fm.end = i
		}
	}
	if fm.end < 0 {
		fm.errors = []string{"frontmatter is not closed"}
		return fm
	}
	bad := func(i int, format string, a ...any) {
		fm.errors = append(fm.errors, fmt.Sprintf("frontmatter line %d: ", i+1)+fmt.Sprintf(format, a...))
	}
	seen := map[string]bool{}
	for i := 1; i < fm.end; {
		line := strings.TrimRight(lines[i], "\r\n")
		if blank(line) || strings.HasPrefix(py.LStrip(line), "#") {
			i++
			continue
		}
		m := fmKeyRE.Match(line)
		if m == nil {
			bad(i, "unsupported %s", py.Repr(py.Strip(line)))
			i++
			continue
		}
		key, raw, j := m.Group(1), m.Group(2), i+1
		value, problem := fmScalar(raw)
		if raw == "" {
			items := []any{}
			for ; j < fm.end; j++ {
				im := fmItemRE.Match(strings.TrimRight(lines[j], "\r\n"))
				if im == nil {
					break
				}
				var item any
				if item, problem = fmScalar(im.Group(1)); problem != "" {
					break
				}
				items = append(items, item)
			}
			if len(items) > 0 {
				value = items
			}
		}
		if problem != "" {
			bad(i, "%s", problem)
		}
		if seen[key] {
			bad(i, "duplicate key %s", py.Repr(key))
		}
		seen[key] = true
		fm.entries = append(fm.entries, fmEntry{key, i, j, value})
		i = j
	}
	return fm
}

// parseFrontmatter reads a note. Any error means the frontmatter is outside the supported subset.
func parseFrontmatter(text string) (props *Obj, body string, errors []string) {
	fm := splitFrontmatter(text)
	props = py.NewObject()
	if fm == nil {
		return props, text, []string{"missing frontmatter"}
	}
	if fm.end < 0 {
		return props, text, fm.errors
	}
	for _, e := range fm.entries {
		if !props.Has(e.key) {
			props.Set(e.key, e.value)
		}
	}
	return props, strings.Join(fm.lines[fm.end+1:], ""), fm.errors
}

func propLine(key string, value any) string {
	if s, ok := value.(string); ok && slices.Contains(noteRawKeys, key) {
		return key + ": " + s
	}
	return key + ": " + py.Encode(value, tight)
}

// setProps rewrites each changed note property. A property whose value is already equal keeps its bytes; a missing one is
// inserted at its noteKeys position. Every other line is left byte-identical.
func setProps(text string, changes *Obj) (string, error) {
	var unknown []string
	for _, k := range changes.Keys() {
		if !slices.Contains(noteKeys, k) {
			unknown = append(unknown, k)
		}
	}
	if unknown != nil {
		return "", fail("unknown note keys %s", py.ReprList(unknown))
	}
	fm := splitFrontmatter(text)
	if fm == nil {
		return "", fail("missing frontmatter")
	}
	if fm.errors != nil {
		return "", failLines(fm.errors)
	}
	nl := "\n"
	if strings.HasSuffix(fm.lines[0], "\r\n") {
		nl = "\r\n"
	}
	spans := map[string]fmEntry{}
	for _, e := range fm.entries {
		spans[e.key] = e
	}
	type insert struct {
		pos, rank int
		line      string
	}
	type replacement struct {
		end  int
		line string
	}
	replace, inserts := map[int]replacement{}, []insert{}
	for _, key := range changes.Keys() {
		value := changes.V(key)
		line := propLine(key, value) + nl
		if old, ok := spans[key]; ok {
			if !py.Equal(old.value, value) {
				replace[old.start] = replacement{old.end, line}
			}
			continue
		}
		rank, before, after := slices.Index(noteKeys, key), -1, -1
		for i, k := range noteKeys {
			span, ok := spans[k]
			switch {
			case ok && i < rank:
				before = max(before, span.end)
			case ok && (after < 0 || span.start < after):
				after = span.start
			}
		}
		pos := fm.end
		switch {
		case before >= 0:
			pos = before
		case after >= 0:
			pos = after
		default:
			for pos > 1 && blank(fm.lines[pos-1]) {
				pos--
			}
		}
		inserts = append(inserts, insert{pos, rank, line})
	}
	slices.SortFunc(inserts, func(a, b insert) int { return a.rank - b.rank })
	var out strings.Builder
	for i := 0; i < len(fm.lines); {
		for _, in := range inserts {
			if in.pos == i {
				out.WriteString(in.line)
			}
		}
		if r, ok := replace[i]; ok {
			out.WriteString(r.line)
			i = r.end
		} else {
			out.WriteString(fm.lines[i])
			i++
		}
	}
	return out.String(), nil
}

// noteKind is "task" or "project" for a note with the supervised tag, else nil (the user's own notes are never picked up).
func noteKind(props *Obj) any {
	tags, ok := props.V("tags").([]any)
	if !ok {
		tags = []any{props.V("tags")}
	}
	switch {
	case !py.In(supervisedTag, tags...):
		return nil
	case py.In("project", tags...):
		return "project"
	}
	return "task"
}

var parentAliasRE = py.Compile(`[|\]"]`)

// newNoteText is the text of a new task or project note in the create-task format. parent and follows are note uids;
// parentTitle (the project's title) becomes the alias of the parent link, as the plugin's project command writes it;
// parentTags (the project's project_tag) follow the note's own tags, as the plugin's project command adds them. original
// (the chat message the request was written from) follows the request as a folded 依頼の原文 callout. proposedBy is the
// P-id of the project manager whose proposal the note holds.
func newNoteText(uid, title any, kind, status, assignee any, now string, request, parent, follows, original, proposedBy, parentTitle any, parentTags []string) (string, error) {
	kindName, _ := kind.(string)
	if noteTags[kindName] == nil {
		return "", fail("note kind must be task or project, got %s", py.ReprV(kind))
	}
	if !py.InStrings(status, noteStatuses) || !py.InStrings(assignee, assignees) {
		return "", fail("invalid status/assignee %s/%s", py.ReprV(status), py.ReprV(assignee))
	}
	alias := ""
	if py.Truthy(parentTitle) {
		alias = "|" + parentAliasRE.Sub(strOf(parentTitle), func(*py.M) string { return " " })
	}
	link := func(uid any, alias string) any {
		if !py.Truthy(uid) {
			return nil
		}
		return "[[" + py.Str(uid) + alias + "]]"
	}
	values := py.Obj(
		"uid", uid, "title", title, "para", "Project", "aliases", []any{},
		"created_at", py.Slice(now, 0, 10)+" "+py.Slice(now, 11, 19), "archived_at", nil,
		"tags", append(py.List(noteTags[kindName]), py.List(projectTags(py.List(parentTags)))...),
		"start_date", nil, "due_date", nil, "pending_until", nil, "started_at", nil, "completed_at", nil, "agent_cost", nil,
		"status", status, "assignee", assignee, "summary", nil,
		"parent", link(parent, alias), "follows", link(follows, ""), "proposed_by", proposedBy,
	)
	var out strings.Builder
	out.WriteString("---\n")
	for _, k := range noteKeys {
		omitted := values.V(k) == nil && slices.Contains([]string{"parent", "proposed_by", "follows"}, k)
		if values.Has(k) && !omitted && (k != "agent_cost" || kindName == "task") {
			out.WriteString(propLine(k, values.V(k)) + "\n")
		}
	}
	out.WriteString("---\n")
	content := strings.Trim(textOf(request), "\n")
	if quoted := strings.Trim(textOf(original), "\n"); quoted != "" {
		if content != "" {
			content += "\n\n"
		}
		content += strings.Join(append([]string{quoteHead}, quote(quoted)...), "\n")
	}
	var sections []string
	for i, name := range noteSections {
		if kindName == "task" && name == knSection || kindName == "project" && slices.Contains(projectOmittedSections, name) {
			continue
		}
		section := "## " + name + "\n\n"
		if name == "概要" && content != "" {
			section += content + "\n"
		}
		sections = append(sections, section)
		if i == 0 && kindName == "project" {
			sections = append(sections, projectTasksSection())
		}
	}
	return out.String() + strings.Join(sections, "\n"), nil
}
