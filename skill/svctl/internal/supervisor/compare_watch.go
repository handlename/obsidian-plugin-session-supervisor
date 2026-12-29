//go:build compare

package supervisor

import (
	"math"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// memoOf is the memo argument of the Python version, which is a dict.
func memoOf(v any) *watchMemo {
	memo, given := newWatchMemo(), orEmpty(v)
	memo.notes, memo.outbox = py.Strings(py.Or(given.V("notes"), []any{})), py.Strings(py.Or(given.V("outbox"), []any{}))
	if given.Has("pr_at") {
		memo.prAt = seconds(given.V("pr_at"))
	}
	each := func(key string, set func(key string, v any)) {
		values := orEmpty(given.V(key))
		for _, k := range values.Keys() {
			set(k, values.V(k))
		}
	}
	each("sessions", func(k string, v any) { memo.sessions[k] = textArg(v) })
	each("attention", func(k string, v any) { memo.attention[k] = attentionDue{seconds(list(v)[0]), seconds(list(v)[1])} })
	each("pr_seen", func(k string, v any) { memo.prSeen[k] = v })
	each("pr_status", func(k string, v any) { memo.prStatus[k] = list(v) })
	each("pr_problem", func(k string, v any) { memo.prProblem[k] = v })
	return memo
}

// withMemo is the result of a function together with the memo it leaves, as Python has it: without what is empty, the
// permissions, and the transcripts read.
func withMemo(v any, f func(memo *watchMemo) any) any {
	memo := memoOf(v)
	result, left := f(memo), py.NewObject()
	set := func(key string, value any) {
		if py.Truthy(value) {
			left.Set(key, value)
		}
	}
	set("notes", py.List(memo.notes))
	set("outbox", py.List(memo.outbox))
	if !math.IsInf(memo.prAt, -1) {
		left.Set("pr_at", memo.prAt)
	}
	attention := map[string]any{}
	for key, due := range memo.attention {
		attention[key] = []any{due.at, due.gap}
	}
	set("attention", objectFrom(attention))
	set("sessions", objectFrom(memo.sessions))
	set("pr_seen", objectFrom(memo.prSeen))
	set("pr_status", objectFrom(memo.prStatus))
	set("pr_problem", objectFrom(memo.prProblem))
	return []any{result, left}
}

func objectFrom[V any](values map[string]V) *Obj {
	out := py.NewObject()
	for key, value := range values {
		out.Set(key, value)
	}
	return out
}

func init() {
	addFunctions(map[string]func(a []any) any{
		"watch_messages": func(a []any) any {
			return withMemo(a[3], func(memo *watchMemo) any { return py.List(watchMessages(py.Dict(a[0]), list(a[1]), a[2], memo)) })
		},
		"attention_message": func(a []any) any {
			return withMemo(a[1], func(memo *watchMemo) any {
				return attentionMessage(py.Dict(a[0]), memo.attention, seconds(a[2]), seconds(a[3]))
			})
		},
		"_pr_from_graphql": func(a []any) any { return prFromGraphQL(py.Dict(a[0])) },
		"fetch_prs": func(a []any) any {
			return attempt(func() (any, error) { return fetchPRs(replayRunner(a[0]), py.Strings(a[1])) })
		},
		"classify_pr_comment": func(a []any) any {
			next := replay(a[2])
			return attempt(func() (any, error) {
				who, err := classifyPRComment(py.Dict(a[0]), a[1], func(name string) (bool, error) { ok, _ := next(name); return ok == true, nil })
				if who == "" {
					return nil, err
				}
				return who, err
			})
		},
		"pr_comment_message": func(a []any) any {
			next := replay(a[5])
			canWrite := func(name string) (bool, error) { ok, _ := next(name); return ok == true, nil }
			return attempt(func() (any, error) {
				message, seen, err := prCommentMessage(a[0], textArg(a[1]), list(a[2]), a[3], a[4], canWrite)
				return []any{message, seen}, err
			})
		},
		"pr_comment_poll": func(a []any) any {
			return withMemo(a[4], func(memo *watchMemo) any {
				return attempt(func() (any, error) {
					messages, err := prCommentPoll(py.Dict(a[0]), py.Dict(a[1]), py.Dict(a[2]), replayRunner(a[3]), memo)
					return py.List(messages), err
				})
			})
		},
		"_pr_rows": func(a []any) any {
			out := []any{}
			for _, row := range prRows(textArg(a[0])) {
				out = append(out, row)
			}
			return out
		},
		"pr_status_message": func(a []any) any { return prStatusMessage(a[0], textArg(a[1]), py.Dict(a[2]), a[3]) },
		"parse_pr_status_message": func(a []any) any {
			return attempt(func() (any, error) {
				taskID, url, status, title, err := parsePRStatusMessage(textArg(a[0]))
				return []any{taskID, url, status, title}, err
			})
		},
		"pr_ci_message":       func(a []any) any { return prCIMessage(py.Dict(a[0]), textArg(a[1]), py.Dict(a[2])) },
		"pr_conflict_message": func(a []any) any { return prConflictMessage(py.Dict(a[0]), textArg(a[1]), py.Dict(a[2])) },
		"pr_status_rows": func(a []any) any {
			out := []any{}
			for _, tracked := range prStatusRows(py.Dict(a[0]), py.Dict(a[1])) {
				out = append(out, []any{tracked.task, tracked.row})
			}
			return out
		},
		"pr_status_poll": func(a []any) any {
			return withMemo(a[3], func(memo *watchMemo) any {
				return py.List(prStatusPoll(py.Dict(a[0]), py.Dict(a[1]), py.Dict(a[2]), memo, py.Dict(a[4])))
			})
		},
		"pr_status_ops": func(a []any) any {
			return attempt(func() (any, error) {
				return prStatusOps(textArg(a[0]), textArg(a[1]), textArg(a[2]), py.Dict(a[3]), textArg(a[4]), a[5])
			})
		},
		"tab_renames": func(a []any) any { return tabRenames(py.Dict(a[0]), list(a[1]), textArg(a[2])) },
		"rename_tabs": func(a []any) any {
			return attempt(func() (any, error) { return renameTabs(py.Dict(a[0]), replayRunner(a[1]), textArg(a[2])) })
		},
		"watch_tick": func(a []any) any {
			next := replay(a[5])
			clock := func() float64 { v, _ := next(); return seconds(v) }
			return withMemo(a[3], func(memo *watchMemo) any {
				return attempt(func() (any, error) {
					sent, err := watchTick(textArg(a[0]), textArg(a[1]), replayRunner(a[2]), memo, seconds(a[4]), clock, seconds(a[6]))
					return py.List(sent), err
				})
			})
		},
	})
}
