package supervisor

import (
	"errors"
	"fmt"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// The hook must never fail the session start.
func cmdDigest(a args.Values) (code int, err error) {
	unreadable := func(problem string) {
		fmt.Fprintf(Stdout, "[session-supervisor] state not readable at %s (%s); use the session-supervisor skill to recover.\n", a.S("state"), problem)
	}
	defer func() {
		if problem := recover(); problem != nil {
			unreadable(fmt.Sprint(problem))
		}
	}()
	state, err := loadView(a.S("state"), false)
	if err != nil {
		unreadable(exceptionText(err))
		return 0, nil
	}
	sup := py.Dir(py.AbsPath(a.S("state")))
	_, _, reference, err := notesRoot(sup)
	if err != nil {
		if errors.As(err, new(*py.UnicodeError)) {
			unreadable(exceptionText(err))
			return 0, nil
		}
		reference = nil
	}
	var prefix any
	if name, err := dirNamePrefix(sup); err == nil {
		prefix = name
	} else if errors.As(err, new(*py.UnicodeError)) {
		unreadable(exceptionText(err))
		return 0, nil
	}
	text := digest(state, py.AbsPath(a.S("state")), digestLimit, reference, prefix)
	encodable(text)
	fmt.Fprintln(Stdout, text)
	return 0, nil
}

func cmdParseReport(a args.Values) (int, error) {
	text, err := readTextArg(a.S("file"))
	if err != nil {
		return 0, err
	}
	result := parseReport(text, a.V("expect-task"), a.V("expect-worker"), a.Flag("allow-awaiting-manager"))
	ok := py.Truthy(result.At("ok"))
	if a.S("state") != "" && ok {
		if err := checkReport(a.S("state"), result); err != nil {
			return 0, err
		}
	}
	printJSON(result)
	if !ok {
		return 1, nil
	}
	return 0, nil
}

// checkReport adds to the result how the report meets the done criteria of the task's note.
func checkReport(statePath string, result *Obj) error {
	v, err := readJSON(statePath)
	if err != nil {
		return err
	}
	report := py.Dict(result.At("report"))
	if err := requireV3(v, statePath); err != nil {
		return err
	}
	state := v.(*Obj)
	first := func(key string, id any) *Obj {
		for _, item := range py.Items(state.At(key)) {
			if o := py.Dict(item); py.Equal(o.V("id"), id) {
				return o
			}
		}
		return nil
	}
	worker := first("workers", report.At("worker_id"))
	if worker == nil {
		return nil
	}
	task := first("tasks", worker.V("task_id"))
	if task == nil {
		return nil
	}
	sections, err := briefNoteSections(statePath, state, py.Str(worker.At("id")))
	if err != nil {
		return err
	}
	if uid := task.V("uid"); py.Truthy(uid) && sections.Len() == 0 {
		return fail("the note %s of %s is not in the vault or has no sections; its done "+
			"criteria cannot be checked", py.Str(uid), py.Str(task.At("id")))
	}
	checked := criteriaCheck(sections.V(doneWhenSection), report, task, worker, py.Items(state.At("workers")), parseSubtasks(sections.S(stSection)))
	if checked.Len() > 0 {
		if py.Truthy(checked.At("failures")) {
			checked.Set("format", criteriaRule)
		}
		result.Set("criteria", checked)
	}
	return nil
}

func cmdSerialCheck(a args.Values) (int, error) {
	view, err := loadView(a.S("state"), true)
	if err != nil {
		return 0, err
	}
	status, err := serialStatus(view, a.S("task"), a.V("cwd"))
	if err != nil {
		return 0, err
	}
	printJSON(objOrNil(status))
	return 0, nil
}

func cmdCheckCwd(a args.Values) (int, error) {
	view, err := loadView(a.S("state"), true)
	if err != nil {
		return 0, err
	}
	if cwdBusy(view, locations.Real(a.S("cwd"))) {
		fmt.Fprintln(Stdout, "busy")
	} else {
		fmt.Fprintln(Stdout, "free")
	}
	return 0, nil
}
