package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	digestLimit      = 10000
	digestOmittedIDs = 100
	coreRules        = ".supervisor/core-rules.md"
)

func digestFollowUp(ua *Obj) string {
	followUp, ok := ua.V("follow_up").(*Obj)
	if !ok {
		return ""
	}
	tail := ""
	if url := followUp.V("url"); py.Truthy(url) && !contains(py.Or(ua.V("description"), ""), url) {
		tail = " " + py.Str(url)
	}
	return fmt.Sprintf(" [follow-up %s %s]%s", py.Str(followUp.V("rule")), py.Str(followUp.V("close_on")), tail)
}

// digest: prefix is the name_prefix of the hc terminal names shown for herdr sessions, or nil to leave them out;
// reference is a string or nil.
func digest(state *Obj, statePath string, limit int, reference, prefix any) string {
	str := func(o *Obj, key string) string { return py.Str(o.V(key)) }
	sup := py.NewObject()
	if state.Has("supervisor") {
		sup = py.Dict(state.V("supervisor"))
	}
	workerList, taskList := objectsAt(state, "workers"), objectsAt(state, "tasks")
	workers := byID(workerList)
	rules := py.Join(py.Dir(py.AbsPath(statePath)), coreRules)
	lines := []string{
		fmt.Sprintf("[session-supervisor] state rev %s (updated %s)", str(state, "rev"), str(state, "updated_at")),
		"Before acting: use the session-supervisor skill, run its capability check, then reconcile workers with the live session list.",
		"state: " + statePath,
	}
	add := func(line string) { lines = append(lines, line) }
	if prefix == nil {
		add("warning: the ## Locations of CLAUDE.md is unreadable; hc terminal names are left out")
	}
	if path, _ := reference.(string); path != "" {
		note := "(missing: create it when there is something to record)"
		if py.Exists(path) {
			note = "(read it at session start; you may append what you learn)"
		}
		add("reference: " + path + " " + note)
	}
	consent := "missing (ask the user once)"
	if truthyAt(sup, "termination_consent") {
		consent = "recorded"
	}
	add("supervisor session_ids: " + orNone(joinList(listOrEmpty(sup, "session_ids"))))
	add("termination_consent: " + consent)
	if py.Exists(rules) {
		add("core rules: " + rules + " (read it unless it is in your system prompt)")
	}
	add(fmt.Sprintf("history tasks: %d", len(listAt(state, "history"))))
	add("user actions:")
	var projectList []*Obj
	for _, item := range projects(state) {
		if p, ok := item.(*Obj); ok {
			projectList = append(projectList, p)
		}
	}
	section := len(lines)
	for _, p := range projectList {
		for _, ua := range objectsAt(p, "user_actions") {
			add(fmt.Sprintf("- %s %s: %s", str(p, "id"), str(ua, "id"), str(ua, "description")))
		}
	}
	for _, t := range taskList {
		for _, ua := range objectsAt(t, "user_actions") {
			add(fmt.Sprintf("- %s %s: %s%s", str(t, "id"), str(ua, "id"), str(ua, "description"), digestFollowUp(ua)))
		}
	}
	if len(lines) == section {
		add("- (none)")
	}
	var holds []string
	for _, o := range slices.Concat(projectList, taskList) {
		if orEmpty(o.V("user_hold")).S("reason") == "invalid" {
			holds = append(holds, fmt.Sprintf("- %s note %s (%s): status/assignee outside the transition table; ask the user to set listed values",
				str(o, "id"), str(o, "uid"), str(o, "note")))
		}
	}
	if holds != nil {
		add("notes on hold (invalid values):")
		lines = append(lines, holds...)
	}
	if projectList != nil {
		add("projects:")
	}
	for _, p := range projectList {
		m, id := orEmpty(p.V("manager")), p.V("id")
		var mine, reviews []any
		for _, t := range taskList {
			if py.Equal(t.V("project_id"), id) {
				mine = append(mine, t.V("id"))
			}
		}
		for _, w := range workerList {
			if py.In(w.V("task_id"), mine...) && orEmpty(w.V("review")).S("state") == "requested" {
				reviews = append(reviews, orEmpty(w.V("review")).V("id"))
			}
		}
		tail := ""
		if truthyAt(p, "close") {
			tail = " | closed"
		}
		if prefix != nil && m.S("runtime") == "herdr" {
			tail += " | terminal " + py.Str(prefix) + managerHandle(p)
		}
		add(fmt.Sprintf("- %s %s | manager %s %s | doc %s | open reviews: %s | tasks: %s%s", py.Str(id), str(p, "name"),
			str(m, "session_id"), str(m, "observed_state"), str(p, "context_doc_url"),
			orNone(joinList(reviews)), orNone(joinList(mine)), tail))
	}
	add("tasks:")
	for _, t := range taskList {
		var own []string
		for _, wid := range listAt(t, "worker_ids") {
			w := find(workers, wid)
			line := py.Str(wid) + " " + str(w, "observed_state")
			if prefix != nil && truthyAt(w, "handle") && w.S("runtime") != "cloud" {
				line += " terminal " + py.Str(prefix) + str(w, "handle")
			}
			own = append(own, line)
		}
		project, after := "", ""
		if truthyAt(t, "project_id") {
			project = "[" + str(t, "project_id") + "] "
		}
		if truthyAt(t, "after") {
			after = " | after " + str(t, "after")
		}
		if truthyAt(t, "batch") {
			after += " | batch " + str(t, "batch")
		}
		if truthyAt(t, "confirms") {
			after += " | confirms " + joinList(t.V("confirms"))
		}
		if wait, ok := t.V("external_wait").(*Obj); ok {
			after += " | external wait: " + str(wait, "for")
		}
		add(fmt.Sprintf("- %s%s [%s] %s | next: %s%s | workers: %s", project, str(t, "id"), str(t, "status"), str(t, "title"),
			str(t, "next_action"), after, strings.Join(own, "; ")))
	}
	if len(taskList) == 0 {
		add("- (none)")
	}
	return truncateDigest(lines, idsOf(taskList), statePath, limit)
}

func orNone(s string) string {
	if s == "" {
		return "(none)"
	}
	return s
}

// truncateDigest leaves out whole lines from the end, which are the tasks, and names the tasks left out.
func truncateDigest(lines []string, ids []any, statePath string, limit int) string {
	out := strings.Join(lines, "\n")
	for kept := len(lines) - 1; kept >= 0 && py.Len(out) > limit; kept-- {
		omitted := ids[max(len(ids)-(len(lines)-kept), 0):]
		names := joinList(omitted[:min(len(omitted), digestOmittedIDs)])
		if len(omitted) > digestOmittedIDs {
			names += ", ..."
		}
		if names != "" {
			names = "; tasks not shown: " + names
		}
		out = strings.Join(append(slices.Clone(lines[:kept]), fmt.Sprintf("... (truncated%s; read %s)", names, statePath)), "\n")
	}
	return out
}
