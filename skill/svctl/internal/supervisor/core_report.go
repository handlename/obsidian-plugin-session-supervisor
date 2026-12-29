package supervisor

import (
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	reportRE           = py.Compile("```supervisor-report[ \t]*\r?\n(.*?)\r?\n[ \t]*```", "s")
	reportFields       = []string{"task_id", "worker_id", "status", "summary", "artifacts", "blockers", "next_action"}
	reportArtifactKeys = []string{"branch", "commit", "pr", "ci"}
)

// parseReport is {ok: true, report} or {ok: false, error}. task and worker are the expected ids, or nil.
func parseReport(text string, task, worker any, allowAwaitingManager bool) *Obj {
	bad := func(problem string) *Obj { return py.Obj("ok", false, "error", problem) }
	blocks := reportRE.FindAll(text)
	if len(blocks) == 0 {
		return bad("no supervisor-report block found")
	}
	value, err := py.Decode(blocks[len(blocks)-1].Group(1))
	if err != nil {
		return bad("invalid JSON in supervisor-report block: " + err.Error())
	}
	report, ok := value.(*Obj)
	if !ok {
		return bad("supervisor-report must be a JSON object")
	}
	var missing []string
	for _, key := range reportFields {
		if !report.Has(key) {
			missing = append(missing, key)
		}
	}
	if missing != nil {
		return bad("missing fields: " + py.ReprList(missing))
	}
	status := report.S("status")
	if !py.InStrings(report.V("status"), reportStatuses) || status == "awaiting_manager" && !allowAwaitingManager {
		return bad("invalid status " + py.ReprV(report.V("status")))
	}
	for _, key := range []string{"task_id", "worker_id", "summary", "next_action"} {
		if !isString(report.V(key)) {
			return bad(key + " must be a string")
		}
	}
	if !listOf(report.V("blockers"), isString) {
		return bad("blockers must be a list of strings")
	}
	artifacts, ok := report.V("artifacts").(*Obj)
	if !ok {
		return bad("artifacts must be an object")
	}
	for _, key := range reportArtifactKeys {
		if !optional(artifacts, key, isString) {
			return bad("artifacts." + key + " must be a string")
		}
	}
	filled := func(v any) bool { s, _ := v.(string); return py.Strip(s) != "" }
	absolute := func(v any) bool { s, _ := v.(string); return strings.HasPrefix(s, "/") }
	list := func(o *Obj, key string, ok func(any) bool) bool {
		return optional(o, key, func(v any) bool { return listOf(v, ok) })
	}
	switch {
	case !list(artifacts, "files", isString):
		return bad("artifacts.files must be a list of strings")
	case !list(artifacts, "docs", isHTTPURL):
		return bad("artifacts.docs must be a list of http(s) urls")
	case py.In(status, "needs_input", "blocked", "awaiting_manager") && len(report.L("blockers")) == 0:
		return bad("status " + status + " requires at least one blocker")
	case !list(report, "answered", func(v any) bool {
		a, _ := v.(*Obj)
		return filled(a.V("question")) && filled(a.V("answer"))
	}):
		return bad("answered must be a list of {question, answer} with non-empty strings")
	case !list(report, "figures", absolute):
		return bad("figures must be a list of absolute paths")
	case !optional(report, "result", isString):
		return bad("result must be a string")
	case !list(report, "explainers", absolute):
		return bad("explainers must be a list of absolute paths")
	case !list(report, "subtasks_done", func(v any) bool { return matches(stIDRE, v) }):
		return bad("subtasks_done must be a list of ST-NNNN ids")
	case !list(report, "subtasks_plan", func(v any) bool {
		p, _ := v.(*Obj)
		return filled(p.V("text")) && !strings.Contains(p.S("text"), "\n") &&
			optional(p, "done", func(v any) bool { _, ok := v.(bool); return ok })
	}):
		return bad("subtasks_plan must be a list of {text, done?} with one-line texts")
	case !list(report, "criteria", isObject):
		return bad("criteria must be a list of {text, result, evidence}")
	case task != nil && !py.Equal(report.V("task_id"), task):
		return bad("task_id " + py.ReprV(report.V("task_id")) + " does not match " + py.ReprV(task))
	case worker != nil && !py.Equal(report.V("worker_id"), worker):
		return bad("worker_id " + py.ReprV(report.V("worker_id")) + " does not match " + py.ReprV(worker))
	}
	return py.Obj("ok", true, "report", report)
}
