package supervisor

import (
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const notePropsHeading = "## Note props"

var (
	// Properties the supervisor may set when a note reaches done / archived; the ones it owns or the user delegates with
	// (status, assignee, tags, ids, links) are not among them.
	notePropKeys = []string{"para", "aliases", "archived_at", "start_date", "due_date", "pending_until", "completed_at"}
	notePropLine = py.Compile(`^- ([A-Za-z_]+):(.*)$`)
	nowTokens    = [][2]string{{"YYYY", "%Y"}, {"MM", "%m"}, {"DD", "%d"}, {"HH", "%H"}, {"mm", "%M"}, {"ss", "%S"}}
)

func defaultNoteProps() *Obj {
	return py.Obj("done", py.Obj("completed_at", "{now}"), "archived", py.Obj("archived_at", "{now}"), "now_format", "YYYY-MM-DD HH:mm:ss")
}

// notePropReset is the value of a property in a new note.
func notePropReset(key string) any {
	switch key {
	case "para":
		return "Project"
	case "aliases":
		return []any{}
	}
	return nil
}

// parseNoteProps parses `## Note props` of CLAUDE.md: `- done: k=v, ...`, `- archived: k=v, ...`, `- now_format: <format>`.
// A missing line keeps its default. `{now}` is the time in now_format; `k=` writes null.
func parseNoteProps(text string) (*Obj, []string) {
	lines := locations.StripIgnored(py.SplitLines(text))
	heads := sectionHeads(lines, notePropsHeading)
	props := defaultNoteProps()
	if len(heads) == 0 {
		return props, nil
	}
	var errs []string
	if len(heads) > 1 {
		for _, i := range heads[1:] {
			errs = append(errs, fmt.Sprintf("CLAUDE.md:%d: duplicate '%s' heading", i+1, notePropsHeading))
		}
		return props, errs
	}
	known, seen := props.Keys(), map[string]bool{}
	for i := heads[0] + 1; i < sectionEnd(lines, heads[0]); i++ {
		m := notePropLine.Match(py.RStrip(lines[i]))
		if m == nil {
			continue
		}
		key, value := m.Group(1), py.Strip(m.Group(2))
		add := func(format string, a ...any) {
			errs = append(errs, fmt.Sprintf("CLAUDE.md:%d: ", i+1)+fmt.Sprintf(format, a...))
		}
		switch {
		case !slices.Contains(known, key):
			add("unknown key %s (use %s)", py.Repr(key), py.ReprList(known))
		case seen[key]:
			add("duplicate key %s", py.Repr(key))
		case key == "now_format":
			token := slices.ContainsFunc(nowTokens, func(t [2]string) bool { return strings.Contains(value, t[0]) })
			if !token || strings.Contains(value, "%") {
				add("now_format must use YYYY, MM, DD, HH, mm, ss, got %s", py.Repr(value))
			} else {
				props.Set(key, value)
			}
		default:
			pairs := py.NewObject()
			for part := range strings.SplitSeq(value, ",") {
				if part = py.Strip(part); part == "" {
					continue
				}
				name, val, found := strings.Cut(part, "=")
				name, val = py.Strip(name), py.Strip(val)
				if !found || !slices.Contains(notePropKeys, name) || pairs.Has(name) {
					add("%s must be <key>=<value> once per key, with a key in %s", py.Repr(part), py.ReprList(notePropKeys))
				} else {
					pairs.Set(name, py.Or(val, nil))
				}
			}
			props.Set(key, pairs)
		}
		seen[key] = true
	}
	return props, errs
}

func notePropsFor(statePath string) (*Obj, error) {
	text, err := claudeMDText(py.Join(py.Dir(py.AbsPath(statePath)), "CLAUDE.md"))
	if err != nil {
		return nil, err
	}
	props, errs := parseNoteProps(text)
	if len(errs) > 0 {
		return nil, failLines(errs)
	}
	return props, nil
}

func formatNow(now, format string) string {
	for _, t := range nowTokens {
		format = strings.ReplaceAll(format, t[0], t[1])
	}
	t, err := py.FromISO(now)
	if err != nil {
		py.Raise("ValueError", "%s", err)
	}
	return py.Strftime(t, format)
}

// dateProps is the properties a note gets when it reaches done / archived (`## Note props`).
func dateProps(status, now string, conf *Obj) *Obj {
	out := py.NewObject()
	if !conf.Has(status) {
		return out
	}
	values := py.Dict(conf.V(status))
	for _, k := range values.Keys() {
		v := values.V(k)
		if v == "{now}" {
			v = formatNow(now, conf.S("now_format"))
		}
		out.Set(k, v)
	}
	return out
}

// resetProps is back to the values of a new note for every property `## Note props` sets, when a note leaves done /
// archived.
func resetProps(props, conf *Obj) *Obj {
	keys := conf.O("done").Copy()
	keys.Update(conf.O("archived"))
	out := py.NewObject()
	for _, k := range keys.SortedKeys() {
		if reset := notePropReset(k); !py.In(props.V(k), nil, "", reset) {
			out.Set(k, reset)
		}
	}
	return out
}

// justStarted reports whether this commit records the first start of a live task (a worker's session) or project (its
// manager's). Only the step itself counts, so work that started before `started_at` existed never gets a made-up time,
// and a revived task (`art_from`) or a replaced manager is no first start.
func justStarted(kind string, item, workers, current *Obj) bool {
	var sessions, before []*Obj
	var revived bool
	if kind == "project" {
		manager := dictOrEmpty(item.V("manager"))
		sessions, revived = []*Obj{manager}, py.Truthy(manager.V("previous_session_ids"))
		for _, p := range objects(itemsAt(current, "projects")) {
			if py.Equal(p.At("id"), item.At("id")) {
				before = append(before, dictOrEmpty(p.V("manager")))
			}
		}
	} else {
		revived = item.Has("art_from")
		for _, wid := range itemsAt(item, "worker_ids") {
			sessions = append(sessions, workers.O(py.Str(wid)))
		}
		var ids []any
		for _, t := range objects(itemsAt(current, "tasks")) {
			if py.Equal(t.At("id"), item.At("id")) {
				ids = append(ids, itemsAt(t, "worker_ids")...)
			}
		}
		for _, w := range objects(itemsAt(current, "workers")) {
			if py.In(w.At("id"), ids...) {
				before = append(before, w)
			}
		}
	}
	// A launch given up as missing never started, but a missing session seen before may have.
	return !revived && slices.ContainsFunc(sessions, func(s *Obj) bool { return !py.In(observedState(s), "none", "missing") }) &&
		!slices.ContainsFunc(before, func(s *Obj) bool { return observedState(s) != "none" })
}

func observedState(session *Obj) any {
	if !session.Has("observed_state") {
		return "none"
	}
	return session.V("observed_state")
}
