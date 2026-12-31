package supervisor

import (
	"fmt"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const advisorKey = "advisor"

func dirLocations(dir string) (map[string]string, error) {
	text, err := claudeMDText(py.Join(dir, "CLAUDE.md"))
	if err != nil {
		return nil, err
	}
	values, errs := parseLocations(text)
	if len(errs) > 0 {
		return nil, failLines(errs)
	}
	return values, nil
}

func cmdLocations(a args.Values) (int, error) {
	values, err := dirLocations(a.S("dir"))
	if err != nil {
		return 0, err
	}
	value := values[a.S("key")]
	if value != "" && a.S("key") == advisorKey {
		value = locations.Real(value)
	}
	fmt.Fprintln(Stdout, value)
	return 0, nil
}

// workerRules is the standing rules of worker ident, which `launch-plan --rules` puts after its prompt.
func workerRules(state *Obj, statePath, ident, prefix string) (string, error) {
	kind, session, cwd, _, err := herdrTarget(state, ident)
	if err != nil {
		return "", err
	}
	if kind != "worker" {
		return "", fail("%s is no worker: a manager has no standing rules (references/manager-prompt.md)", ident)
	}
	sections, err := briefNoteSections(statePath, state, ident)
	if err != nil {
		return "", err
	}
	text := workerRulesText
	if len(doneCriteria(sections.V(doneWhenSection))) > 0 && !pushOnly(session) {
		text += criteriaRule
	}
	lang := map[string]string{"ja": "Japanese", "en": "English"}[noteLang(requestText(sections.V(overviewSection)))]
	for _, field := range [][2]any{
		{"worker.id", ident}, {"task.id", session.V("task_id")}, {"worker.cwd", cwd}, {"supervisor_terminal", prefix + "sv"},
		{"task.lang_name", lang}, {"figures_dir", figuresDir(supervisorDir(statePath), ident)},
	} {
		value, ok := py.Or(field[1], "").(string)
		if !ok {
			py.Raise("TypeError", "replace() argument 2 must be str, not %s", py.TypeName(field[1]))
		}
		text = strings.ReplaceAll(text, "{"+field[0].(string)+"}", value)
	}
	return text, nil
}

// readState reads a state file that must have the current schema.
func readState(path string) (*Obj, error) {
	state, err := readJSON(path)
	if err != nil {
		return nil, err
	}
	if err := requireV3(state, path); err != nil {
		return nil, err
	}
	return py.Dict(state), nil
}

func cmdWorkerRules(a args.Values) (int, error) {
	state, err := readState(a.S("state"))
	if err != nil {
		return 0, err
	}
	prefix, err := dirNamePrefix(supervisorDir(a.S("state")))
	if err != nil {
		return 0, err
	}
	text, err := workerRules(state, a.S("state"), a.S("worker"), prefix)
	if err != nil {
		return 0, err
	}
	fmt.Fprint(Stdout, text)
	return 0, nil
}

// advisorBrief is the brief of sv-advisor (passed with --append-system-prompt by `svctl session`). It fails when `advisor` is not
// set or is not a directory outside the supervisor directory.
func advisorBrief(dir string) (string, error) {
	dir = locations.Real(dir)
	values, err := dirLocations(dir)
	if err != nil {
		return "", err
	}
	value, ok := values[advisorKey]
	if !ok {
		return "", fail("no %s in the %s of %s/CLAUDE.md", advisorKey, locationsHeading, dir)
	}
	cwd := locations.Real(value)
	if !py.IsDir(cwd) {
		return "", fail("%s %s is not a directory", advisorKey, cwd)
	}
	if locations.Under(cwd, dir) {
		return "", fail("%s %s must lie outside the supervisor directory %s", advisorKey, cwd, dir)
	}
	prefix := values["name_prefix"]
	return strings.NewReplacer("{dir}", dir, "{cwd}", cwd, "{prefix}", prefix, "{terminal}", prefix+"sv-advisor").Replace(advisorBriefText), nil
}

func cmdAdvisorBrief(a args.Values) (int, error) {
	brief, err := advisorBrief(a.S("dir"))
	if err != nil {
		return 0, err
	}
	fmt.Fprint(Stdout, brief)
	return 0, nil
}

// guardBlocked is the only exit code of `guard` that the hook turns into a block (guardHookCommand).
const guardBlocked = 3

func cmdVersion(args.Values) (int, error) {
	fmt.Fprintln(Stdout, SourceHash)
	return 0, nil
}
