//go:build compare

package supervisor

import (
	"io"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// replayRunner is a runner(argv) argument.
func replayRunner(v any) runner {
	run := replayRun(v)
	return func(argv ...string) (Result, error) { return run(Command{Argv: argv}) }
}

// replayRef is a read_ref(id) argument.
func replayRef(v any) func(string) any {
	next := replay(v)
	return func(id string) any {
		answer, ok := next(id)
		if !ok {
			raiseState(fail("not the recorded call: %s", id))
		}
		return answer
	}
}

// attempt is the result of a function that may fail or raise.
func attempt(f func() (any, error)) (out any) {
	Stderr = io.Discard
	err := catching(func() (err error) { out, err = f(); return })
	if err != nil {
		return compareError(err)
	}
	return out
}

func textArg(v any) string { s, _ := v.(string); return s }

func list(v any) []any { l, _ := v.([]any); return l }

func count(v any) int { n, _ := py.ToInt(v); return n }

func seconds(v any) float64 {
	if f, ok := v.(float64); ok {
		return f
	}
	return float64(count(v))
}

func argvOr(argv []string, err error) (any, error) { return py.List(argv), err }

func init() {
	addFunctions(map[string]func(a []any) any{
		"parse_project_report": func(a []any) any { return parseProjectReport(textArg(a[0]), a[1]) },
		"plan_actions": func(a []any) any {
			return attempt(func() (any, error) { return planActions(py.Dict(a[0]), a[1], py.Dict(a[2]), list(a[3]), list(a[4])) })
		},
		"parent_project_id": func(a []any) any { return parentProjectID(py.Dict(a[0]), a[1]) },
		"proposal_titles":   func(a []any) any { return proposalTitles(py.Dict(a[0]), textArg(a[1])) },
		"roster": func(a []any) any {
			return attempt(func() (any, error) { return roster(py.Dict(a[0]), a[1], textArg(a[2])) })
		},
		"_parse_time": func(a []any) any {
			t, ok := parseTime(a[0])
			if !ok {
				return nil
			}
			return isoTime(t.Time)
		},
		"waits": func(a []any) any {
			return attempt(func() (any, error) { return waits(py.Dict(a[0]), a[1], count(a[2]), count(a[3]), list(a[4]), a[5]) })
		},
		"vanished_managers": func(a []any) any { return py.List(vanishedManagers(py.Dict(a[0]), list(a[1]))) },
		"manager_reconcile": func(a []any) any {
			events, _ := a[2].(*Obj)
			return managerReconcile(py.Dict(a[0]), list(a[1]), events, a[3], a[4] == true)
		},
		"figures_dir": func(a []any) any { return figuresDir(textArg(a[0]), textArg(a[1])) },
		"missing_done_criteria": func(a []any) any {
			return py.List(missingDoneCriteria(a[0], textArg(a[1])))
		},
		"launch_argv": func(a []any) any {
			related, _ := a[8].(*Obj)
			return attempt(func() (any, error) {
				return argvOr(launchArgv(py.Dict(a[0]), textArg(a[1]), textArg(a[2]), py.Dict(a[3]), a[4], textArg(a[5]), launchBrief{a[6], related, textArg(a[7]), a[9] == true}))
			})
		},
		"cloud_launch_argv": func(a []any) any {
			related, _ := a[5].(*Obj)
			return attempt(func() (any, error) {
				return argvOr(cloudLaunchArgv(py.Dict(a[0]), textArg(a[1]), textArg(a[2]), py.Dict(a[3]), a[4], related))
			})
		},
		"_strip_escapes":      func(a []any) any { return stripEscapes(textArg(a[0])) },
		"parse_cloud_created": func(a []any) any { return objOrNil(parseCloudCreated(textArg(a[0]))) },
		"run_in_pty":          compareRunInPTY,
		"cloud_send_argv": func(a []any) any {
			return attempt(func() (any, error) { return argvOr(cloudSendArgv(py.Dict(a[0]), textArg(a[1]), textArg(a[2]))) })
		},
		"send_argv": func(a []any) any {
			return attempt(func() (any, error) {
				return argvOr(sendArgv(py.Dict(a[0]), textArg(a[1]), textArg(a[2]), textArg(a[3])))
			})
		},
		"resume_argv": func(a []any) any {
			return attempt(func() (any, error) {
				return argvOr(resumeArgv(py.Dict(a[0]), textArg(a[1]), py.Dict(a[2]), textArg(a[3])))
			})
		},
		"check_review_request": compareReviewRequest,
		"resume_command": func(a []any) any {
			return attempt(func() (any, error) {
				dir, argv, err := resumeCommand(py.Dict(a[0]), textArg(a[1]), py.Dict(a[2]), textArg(a[3]))
				return []any{dir, py.List(argv)}, err
			})
		},
		"project_worker_parent": func(a []any) any {
			return attempt(func() (any, error) {
				return projectWorkerParent(py.Dict(a[0]), textArg(a[1]), replayRunner(a[2]), textArg(a[3]))
			})
		},
		"_herdr_sessions": func(a []any) any {
			out := []any{}
			for _, s := range herdrSessions(py.Dict(a[0])) {
				out = append(out, []any{s.handle, s.session})
			}
			return out
		},
		"observe_hc": func(a []any) any { return observeHC(py.Dict(a[0]), list(a[1]), textArg(a[2])) },
		"last_assistant_message": func(a []any) any {
			return objOrNil(lastAssistantMessage(py.Strings(a[0])))
		},
		"transcript_dir_name": func(a []any) any { return transcriptDirName(textArg(a[0])) },
		"_latest_ref":         func(a []any) any { return attempt(func() (any, error) { return latestRef(textArg(a[0])) }) },
		"manager_rows_from_hc": func(a []any) any {
			return managerRowsFromHC(py.Dict(a[0]), textArg(a[1]), list(a[2]), list(a[3]))
		},
		"turn_start": func(a []any) any {
			return attempt(func() (any, error) {
				return turnStart(py.Dict(a[0]), py.Dict(a[1]), list(a[2]), list(a[3]), replayRef(a[4]), textArg(a[5]), textArg(a[6]), a[7]), nil
			})
		},
		"attention": func(a []any) any { return attention(py.Dict(a[0]), py.Dict(a[1]), count(a[2])) },
	})
}

func isoTime(t time.Time) string {
	out := py.ISO(t)
	if t.Nanosecond() != 0 {
		out = out[:19] + t.Format(".000000") + out[19:]
	}
	return out
}

func compareRunInPTY(a []any) any {
	return attempt(func() (any, error) {
		code, output, err := runInPTY(py.Strings(a[0]), textArg(a[1]), time.Duration(seconds(a[2])*float64(time.Second)))
		return []any{code, output}, err
	})
}

func compareReviewRequest(a []any) any {
	next := replay(a[1])
	return attempt(func() (any, error) {
		return nil, checkReviewRequest(textArg(a[0]), func(workerID string) (any, error) {
			body, _ := next(workerID)
			return body, nil
		})
	})
}
