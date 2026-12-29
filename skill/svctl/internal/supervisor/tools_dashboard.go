package supervisor

import (
	"fmt"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	// A task's `priority` prop (A, B, or C) ranks its card in a column: A first, then B, then C; a note without it, or with
	// another value, ranks as B. Cards of one rank are sorted by the last change of the note, newest first.
	priorityFormula = `
  priority_rank: 'if(priority == "A", 1, if(priority == "C", 3, 2))'`
	taskSort = `
    sort:
      - property: formula.priority_rank
        direction: ASC
      - property: file.mtime
        direction: DESC`
	// A task card shows its project as the note's `parent` link (titled, `[[uid|<title>]]`) rather than the bare P-id.
	taskOrder         = "[formula.title, summary, priority, subtasks, task_id, parent]"
	projectOrder      = "[formula.title, summary, project_id, assignee]"
	projectTasksOrder = "[formula.title, summary, priority, task_id, subtasks]"
	defaultGroups     = "[backlog, in progress, pending, done, archived]"
	// The user's kanban also holds the tasks that wait for someone else, in its own column, and its cards say for what.
	userGroups = "[backlog, in progress, waiting, pending, done, archived]"
	// The columns of the separate kanban those tasks had in an earlier layout.
	externalGroups = "[waiting, done, archived]"

	notProject         = `'!file.hasTag("project")'`
	assigneeUserKanban = `assignee.containsAny("user", "external")`
	// `this` is the note that holds the block, and a link equals the file it resolves to, so this matches both `[[<uid>]]`
	// (written by commit) and `[[<path>|<title>]]` (the plugin's project command).
	projectTasksFilter = "'parent == this'"
)

// Where the tasks that wait for someone else (waiting / external) are shown: on the user's kanban, or, in the layouts
// setup replaces, on a kanban of their own or on none.
const (
	waitsShared = "shared"
	waitsOwn    = "own"
	waitsNone   = "none"
)

var externalKanbanRE = py.Compile(`^#+ 外部の対応待ち\s*$`, "m")

func withWaitingFor(order string) string {
	return strings.Replace(order, "formula.title, ", "formula.title, waiting_for, ", 1)
}

func assigneeIs(who string) string { return fmt.Sprintf(`'assignee == "%s"'`, who) }

type kanban struct {
	name, order, sort, formulas, groups string
	filters                             []string
}

// block is the kanban as a base; templates and root are "" to leave out their filters.
func (k kanban) block(templates, root string) string {
	var filters []string
	if root != "" {
		filters = append(filters, `file.inFolder("`+root+`")`)
	}
	if templates != "" {
		filters = append(filters, `'!file.inFolder("`+templates+`")'`)
	}
	lines := ""
	for _, f := range append(filters, k.filters...) {
		lines += "\n    - " + f
	}
	return "```base" + `
filters:
  and:
    - file.hasTag("supervised")` + lines + `
formulas:
  title: link(file.name, title)` + k.formulas + `
views:
  - type: kanban
    name: ` + k.name + `
    groupBy:
      property: status
      direction: ASC
    order: ` + k.order + k.sort + `
    groupOrder: ` + k.groups + `
    hideEmptyGroups: false
` + "```\n"
}

// taskKanbans is the task kanbans by assignee, each with a heading of this level. filter comes after notProject and
// before the assignee; "" is none.
func taskKanbans(level, order, filter, templates, root, waits string) []string {
	var out []string
	add := func(heading, name, who, order, groups string) {
		filters := []string{notProject}
		if filter != "" {
			filters = append(filters, filter)
		}
		k := kanban{name, order, taskSort, priorityFormula, groups, append(filters, who)}
		out = append(out, level+" "+heading+"\n\n"+k.block(templates, root))
	}
	if waits == waitsShared {
		add("ユーザーの番", "ユーザー", assigneeUserKanban, withWaitingFor(order), userGroups)
	} else {
		add("ユーザーの番", "ユーザー", assigneeIs("user"), order, defaultGroups)
	}
	add("エージェントの番", "エージェント", assigneeIs("agent"), order, defaultGroups)
	if waits == waitsOwn {
		add("外部の対応待ち", "外部", assigneeIs("external"), withWaitingFor(order), externalGroups)
	}
	return out
}

// kanbanSection is the `## タスク` section of a project note: its own tasks on two kanbans by assignee, like the dashboard.
func kanbanSection(waits string) string {
	return "## タスク\n\n" + strings.Join(taskKanbans("###", projectTasksOrder, projectTasksFilter, "", "", waits), "\n")
}

func projectTasksSection() string { return kanbanSection(waitsShared) }

// dashboardText has the tasks on two kanbans by assignee, sorted by priority, and projects, which stay in progress /
// agent until closed, on their own.
func dashboardText(templates, root, waits string) string {
	projects := kanban{"プロジェクト", projectOrder, "", "", defaultGroups, []string{`file.hasTag("project")`}}
	blocks := append(taskKanbans("##", taskOrder, "", templates, root, waits), "## プロジェクト\n\n"+projects.block(templates, root))
	return strings.Join(blocks, "\n")
}

// outdatedKanbans is what is wrong with task kanbans the user edited (a dashboard, a `## タスク` section), or "": tasks in
// waiting / external on a kanban of their own or on none, or cards that do not say what the task waits for.
func outdatedKanbans(text string) string {
	switch {
	case !strings.Contains(text, `assignee == "agent"`):
		return ""
	case externalKanbanRE.Test(text):
		return "the '外部の対応待ち' kanban is retired: its tasks belong on 'ユーザーの番'"
	case !strings.Contains(text, `"external"`):
		return "tasks in waiting / external are not shown"
	case !strings.Contains(text, "waiting_for"):
		return "the cards do not show waiting_for"
	}
	return ""
}

// migratedProjectNote is text with a `## タスク` section that is exactly what an earlier version generated replaced by the
// current one. Only a whole section counts: the older layout is the beginning of the newer one.
func migratedProjectNote(text string) string {
	for _, waits := range []string{waitsOwn, waitsNone} {
		section := kanbanSection(waits)
		var out strings.Builder
		rest := text
		for {
			i := strings.Index(rest, section)
			if i < 0 {
				break
			}
			end := i + len(section)
			after := strings.TrimLeft(rest[end:], "\n")
			lineStart := i > 0 && rest[i-1] == '\n' || i == 0 && (out.Len() == 0 || strings.HasSuffix(out.String(), "\n"))
			if lineStart && (after == "" || strings.HasPrefix(after, "# ") || strings.HasPrefix(after, "## ")) {
				out.WriteString(rest[:i] + projectTasksSection())
			} else {
				out.WriteString(rest[:end])
			}
			rest = rest[end:]
		}
		text = out.String() + rest
	}
	return text
}
