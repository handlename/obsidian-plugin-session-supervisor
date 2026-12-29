package supervisor

import (
	"cmp"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const prReadyText = "マージ可能"

var (
	artKeys      = []string{"n", "g", "kind", "ref", "url", "path", "label", "title", "status", "r"}
	artFields    = []string{"kind", "ref", "url", "path", "label"}
	artCommentRE = py.Compile(`<!--[ \t]*sv-art[ \t]+(.*?)[ \t]*-->`)

	prStatusTexts = map[string]*Obj{
		"state":  py.Obj("draft", "Draft", "open", "Open", "merged", "Merged", "closed", "Closed"),
		"review": py.Obj("approved", "承認済み", "changes_requested", "修正依頼", "review_required", "レビュー待ち", "none", "レビューなし"),
		"ci":     py.Obj("success", "CI 成功", "failure", "CI 失敗", "pending", "CI 実行中", "none", "CI なし"),
	}
)

func artJSON(data any) string {
	return strings.NewReplacer("<", `\u003c`, ">", `\u003e`, "&", `\u0026`).Replace(py.Encode(data, tight))
}

func artText(item *Obj) any {
	if label := item.V("label"); py.Truthy(label) {
		return label
	}
	ref := textOf(item.V("ref"))
	kind := item.At("kind")
	if at := strings.LastIndexByte(ref, '#'); py.Equal(kind, "commit") {
		ref = py.Slice(ref, 0, 10)
	} else if at >= 0 {
		ref = ref[at+1:]
	} else if ref == "" && py.Equal(kind, "pr") {
		ref = followUpLabel(nil, strOf(item.At("url")))
	}
	if ref == "" {
		ref = py.Str(item.V("url"))
	}
	return py.Str(kind) + " " + ref
}

// prStatusText is the display of a pr row's status, e.g. `Open · 承認済み · CI 成功 · マージ可能`.
func prStatusText(status *Obj) string {
	var parts []string
	for _, k := range prStatusFields {
		parts = append(parts, py.Str(prStatusTexts[k].At(strOf(status.At(k)))))
	}
	if py.Truthy(status.V("ready")) {
		parts = append(parts, prReadyText)
	}
	return strings.Join(parts, " · ")
}

func artShown(item *Obj) string {
	switch item.V("kind") {
	case "file":
		return "`" + py.Str(item.V("path")) + "`"
	case "explainer":
		path := textOf(item.V("path"))
		return "[[" + path + "|" + py.Str(py.Or(item.V("label"), path[strings.LastIndexByte(path, '/')+1:])) + "]]"
	}
	shown := strOf(artText(item))
	if py.Truthy(item.V("title")) {
		shown += " " + py.Str(item.V("title"))
	}
	shown = strings.NewReplacer("[", `\[`, "]", `\]`).Replace(shown)
	if py.Truthy(item.V("url")) {
		shown = "[" + shown + "](" + py.Str(item.V("url")) + ")"
	}
	if status := item.V("status"); py.Truthy(status) {
		shown += " " + prStatusText(py.Dict(status))
	}
	return shown
}

// renderArtifactLine is one `## 成果物` line: display text, the sv-art JSON comment, and the block id ^sv-art-<n>.
func renderArtifactLine(item *Obj) string {
	data := py.NewObject()
	for _, k := range artKeys {
		if item.V(k) != nil {
			data.Set(k, item.V(k))
		}
	}
	return "- " + artShown(item) + " <!-- sv-art " + artJSON(data) + " --> ^sv-art-" + py.Str(item.At("n"))
}

// renderArtRows is the artifact line followed by its description line (`desc`), which is display only like the link text.
func renderArtRows(item *Obj) []string {
	rows := []string{renderArtifactLine(item)}
	if desc := item.V("desc"); py.Truthy(desc) {
		rows = append(rows, "  - "+py.Strip(strOf(desc)))
	}
	return rows
}

// childrenEnd is the index after the indented lines right below line i (its child list items).
func childrenEnd(lines []string, i, end int) int {
	j := i + 1
	for j < end && isIndented(lines[j]) && !blank(lines[j]) {
		j++
	}
	return j
}

func isIndented(line string) bool {
	return strings.HasPrefix(line, " ") || strings.HasPrefix(line, "\t")
}

func artErrors(v any) []string {
	data, ok := v.(*Obj)
	if !ok {
		return []string{"sv-art data must be an object"}
	}
	var errors []string
	for _, key := range []string{"n", "g"} {
		if n, _ := py.ToInt(data.V(key)); n < 1 {
			errors = append(errors, key+" must be a positive integer")
		}
	}
	if _, ok := data.V("label").(string); data.Has("label") && !ok {
		errors = append(errors, "label must be a string")
	}
	if desc := data.V("desc"); desc != nil {
		if s, ok := desc.(string); !ok || strings.Contains(s, "\n") {
			errors = append(errors, "desc must be one line")
		}
	}
	if st := data.V("st"); st != nil && !isStID(st) {
		errors = append(errors, "st must be a subtask id, got "+py.ReprV(st))
	}
	if title := data.V("title"); title != nil && (!py.Equal(data.V("kind"), "pr") || !isLine(title)) {
		errors = append(errors, "title must be one non-empty line of a pr row")
	}
	if status := data.V("status"); status != nil {
		errors = append(errors, prStatusErrors(status, data.V("kind"))...)
	}
	return append(errors, validateArtifact("sv-art", pick(data, artFields), nil)...)
}

// pick is the keys of data that it has, in the order of keys.
func pick(data *Obj, keys []string) *Obj {
	out := py.NewObject()
	for _, k := range keys {
		if data.Has(k) {
			out.Set(k, data.V(k))
		}
	}
	return out
}

func prStatusErrors(status, kind any) []string {
	if !py.Equal(kind, "pr") {
		return []string{"status is only for a pr row"}
	}
	values, ok := status.(*Obj)
	if !ok || slices.ContainsFunc(values.Keys(), func(k string) bool { return k != "ready" && !slices.Contains(prStatusFields, k) }) {
		return []string{"status must be an object of " + py.ReprList(prStatusFields) + " and ready"}
	}
	var errors []string
	for _, k := range prStatusFields {
		if !py.InStrings(values.V(k), prStatusValues[k]) {
			errors = append(errors, "status."+k+" must be one of "+py.ReprList(prStatusValues[k]))
		}
	}
	if _, ok := values.V("ready").(bool); values.Has("ready") && !ok {
		errors = append(errors, "status.ready must be a boolean")
	}
	return errors
}

// parseArtifacts reads a `## 成果物` section. Items are sorted by (g, n), not by line position. A line with broken or
// invalid metadata, or sharing its n with another line, is left out and reported.
func parseArtifacts(section any) (items []any, problems []string) {
	type row struct {
		line int
		item *Obj
	}
	var order []string
	found := map[string][]row{}
	for i, line := range strings.Split(strOf(section), "\n") {
		m := artCommentRE.Search(line)
		if m == nil {
			continue
		}
		data, err := py.Decode(m.Group(1))
		if err != nil {
			problems = append(problems, fmt.Sprintf("line %d: invalid sv-art JSON", i+1))
			continue
		}
		if errors := artErrors(data); len(errors) > 0 {
			for _, e := range errors {
				problems = append(problems, fmt.Sprintf("line %d: %s", i+1, e))
			}
			continue
		}
		item := pick(data.(*Obj), artKeys)
		n := py.Str(item.V("n"))
		if found[n] == nil {
			order = append(order, n)
		}
		found[n] = append(found[n], row{i + 1, item})
	}
	items = []any{}
	for _, n := range order {
		if rows := found[n]; len(rows) == 1 {
			items = append(items, rows[0].item)
		} else {
			var numbers []string
			for _, r := range rows {
				numbers = append(numbers, fmt.Sprint(r.line))
			}
			problems = append(problems, "lines "+strings.Join(numbers, ", ")+": duplicate n "+n)
		}
	}
	return sortedArtifacts(items), problems
}

func sortedArtifacts(items []any) []any {
	return slices.SortedStableFunc(slices.Values(items), func(a, b any) int {
		x, y := py.Dict(a), py.Dict(b)
		return cmp.Or(intOf(x.At("g"))-intOf(y.At("g")), intOf(x.At("n"))-intOf(y.At("n")))
	})
}

// groupIncomplete reports that a branch in the group's kinds is not directly followed by a commit.
func groupIncomplete(kinds []string) bool {
	for j, k := range kinds {
		if k == "branch" && (j+1 == len(kinds) || kinds[j+1] != "commit") {
			return true
		}
	}
	return false
}

// artifactsView is the v1 artifacts of the items numbered artFrom or later, in (g, n) order. A group whose branch is not
// directly followed by a commit is incomplete and left out whole.
func artifactsView(items []any, artFrom any) []any {
	if artFrom != nil {
		items = numberedFrom(items, intOf(artFrom))
	}
	view := []any{}
	for sorted := sortedArtifacts(items); len(sorted) > 0; {
		var kinds []string
		var group []any
		g := sorted[0].(*Obj).V("g")
		for len(sorted) > 0 && py.Equal(sorted[0].(*Obj).V("g"), g) {
			item := sorted[0].(*Obj)
			kinds = append(kinds, py.Str(item.At("kind")))
			group = append(group, pick(item, artFields))
			sorted = sorted[1:]
		}
		if !groupIncomplete(kinds) {
			view = append(view, group...)
		}
	}
	return view
}

func numberedFrom(items []any, from int) []any {
	return slices.DeleteFunc(slices.Clone(items), func(item any) bool { return intOf(py.Dict(item).At("n")) < from })
}

// artSHA is the hash of the artifact data in (g, n) order. label and display text are excluded.
func artSHA(items []any) string {
	rows := []any{}
	for _, item := range sortedArtifacts(items) {
		i := item.(*Obj)
		rows = append(rows, []any{i.V("n"), i.V("g"), i.At("kind"), i.V("ref"), i.V("url"), i.V("path")})
	}
	sum := sha256.Sum256([]byte(jsonLine(rows)))
	return hex.EncodeToString(sum[:])
}

func artData(line string) *Obj {
	if m := artCommentRE.Search(line); m != nil {
		if data, err := py.Decode(m.Group(1)); err == nil {
			data, _ := data.(*Obj)
			return data
		}
	}
	return nil
}

func opArtItems(op *Obj, items []any, g, rev any) ([]any, error) {
	name := py.Str(op.V("op"))
	out := []any{}
	for _, v := range items {
		item := py.Dict(v).Copy("g", g, "r", rev)
		if kind := item.V("kind"); py.InStrings(kind, legacyArtifactKinds) {
			return nil, fail("%s: %s is no artifact; record work branches in task.branches", name, kind)
		}
		if errors := artErrors(item); len(errors) > 0 {
			return nil, fail("%s: %s", name, py.ReprList(errors))
		}
		out = append(out, item)
	}
	if len(out) == 0 {
		return nil, fail("%s needs items", name)
	}
	return out, nil
}

func opArtAdd(n *noteEdit, op *Obj) ([]string, error) {
	items := py.Items(py.Or(op.V("items"), []any{}))
	g := op.V("g")
	if !py.Truthy(g) {
		g = nil
		if len(items) > 0 {
			g = py.Dict(items[0]).V("n")
		}
	}
	items, err := opArtItems(op, items, g, n.rev)
	if err != nil {
		return nil, err
	}
	var added, block []string
	for _, item := range objects(items) {
		id := "sv-art-" + py.Str(item.V("n"))
		if !hasBlock(n.lines, id) {
			block = append(block, renderArtRows(item)...)
			added = append(added, id)
		}
	}
	if block != nil {
		if err := n.insertInSection(artSection, block); err != nil {
			return nil, err
		}
	}
	n.linkToSubtasks(items)
	return added, nil
}

func opArtSet(n *noteEdit, op *Obj) ([]string, error) {
	i := -1
	head, sectionStop, ok := sectionSpan(n.lines, artSection)
	for k := head; ok && k < sectionStop && i < 0; k++ {
		if py.Equal(artData(n.lines[k]).V("n"), op.At("n")) {
			i = k
		}
	}
	if i < 0 {
		n.problem("art_set %s: artifact line not found", py.Str(op.At("n")))
		return nil, nil
	}
	data := artData(n.lines[i])
	if py.Equal(py.Dict(data).V("r"), n.rev) {
		return nil, nil
	}
	oldURL := data.V("url")
	fields := objectOf(op.V("fields"))
	for _, key := range fields.Keys() {
		if key == "desc" {
			continue
		}
		if key != "status" && key != "title" && !slices.Contains(artFields, key) {
			return nil, fail("art_set cannot change %s", py.Repr(key))
		}
		if value := fields.V(key); value == nil {
			data.Del(key)
		} else {
			data.Set(key, value)
		}
	}
	data.Set("r", n.rev)
	if errors := artErrors(data); len(errors) > 0 {
		return nil, fail("art_set: %s", py.ReprList(errors))
	}
	line := n.lines[i]
	m := artCommentRE.Search(line)
	shown := line[:m.Start(0)]
	explainer := py.Equal(data.V("kind"), "explainer")
	if fields.Has("status") || fields.Has("title") || explainer && (fields.Has("path") || fields.Has("label")) {
		shown = "- " + artShown(data) + " "
	}
	if url := data.V("url"); py.Truthy(oldURL) && py.Truthy(url) && !py.Equal(url, oldURL) {
		before, after := "]("+py.Str(oldURL)+")", "]("+py.Str(url)+")"
		shown = strings.ReplaceAll(shown, before, after)
		head, end, _ := sectionSpan(n.lines, stSection)
		for k := head; k < end; k++ {
			if isIndented(n.lines[k]) {
				n.lines[k] = strings.ReplaceAll(n.lines[k], before, after)
			}
		}
	}
	n.lines[i] = shown + "<!-- sv-art " + artJSON(pick(data, artKeys)) + " -->" + line[m.End(0):]
	if fields.Has("desc") {
		var rows []string
		if desc := py.Strip(textOf(fields.V("desc"))); desc != "" {
			rows = []string{"  - " + desc}
		}
		n.lines = slices.Replace(n.lines, i+1, childrenEnd(n.lines, i, sectionStop), rows...)
	}
	return nil, nil
}

func opArtReplaceGroup(n *noteEdit, op *Obj) ([]string, error) {
	g := op.V("g")
	items, err := opArtItems(op, py.Items(py.Or(op.V("items"), []any{})), g, n.rev)
	if err != nil {
		return nil, err
	}
	var ids, rows []string
	for _, item := range objects(items) {
		ids = append(ids, "sv-art-"+py.Str(item.V("n")))
	}
	if slices.ContainsFunc(ids, func(id string) bool { return hasBlock(n.lines, id) }) {
		return nil, nil
	}
	for _, item := range objects(items) {
		rows = append(rows, renderArtRows(item)...)
	}
	head, end, err := n.ensureSection(artSection)
	if err != nil {
		return nil, err
	}
	var group []int
	for i := head + 1; i < end; i++ {
		if py.Equal(artData(n.lines[i]).V("g"), g) {
			group = append(group, i)
		}
	}
	if group == nil {
		if err := n.insertInSection(artSection, rows); err != nil {
			return nil, err
		}
		n.linkToSubtasks(items)
		return ids, nil
	}
	oldLinks := map[string]bool{}
	for _, i := range group {
		shown := n.lines[i][:artCommentRE.Search(n.lines[i]).Start(0)]
		oldLinks["  - "+py.Strip(py.Slice(shown, 2, -1))] = true
	}
	for _, i := range slices.Backward(group) {
		n.lines = slices.Delete(n.lines, i, childrenEnd(n.lines, i, len(n.lines)))
	}
	n.lines = slices.Insert(n.lines, group[0], rows...)
	if head, end, ok := sectionSpan(n.lines, stSection); ok {
		kept := slices.DeleteFunc(slices.Clone(n.lines[head+1:end]), func(line string) bool { return oldLinks[line] })
		n.lines = slices.Replace(n.lines, head+1, end, kept...)
	}
	n.linkToSubtasks(items)
	return ids, nil
}
