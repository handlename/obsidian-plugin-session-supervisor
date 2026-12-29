//go:build compare

package supervisor

import "github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"

func withLines(value any, lines []string) any { return []any{value, py.List(lines)} }

func orError(value any, err error) any {
	if err != nil {
		return compareError(err)
	}
	return value
}

func indexOr(o *Obj) any {
	if o == nil {
		return nil
	}
	return o
}

func compareRelief(v any) relief {
	o, _ := v.(*Obj)
	return relief{o.L("workers"), o.L("user_actions")}
}

func init() {
	addFunctions(map[string]func(a []any) any{
		"serialize":       func(a []any) any { return serialize(a[0]) },
		"empty_state":     func(a []any) any { return emptyState(a[0].(string)) },
		"_is_http_url":    func(a []any) any { return isHTTPURL(a[0]) },
		"_finished":       func(a []any) any { return finished(py.Dict(a[0])) },
		"_occupies":       func(a []any) any { return occupies(py.Dict(a[0])) },
		"_cwds_overlap":   func(a []any) any { return cwdsOverlap(a[0].(string), a[1].(string)) },
		"cwd_busy":        func(a []any) any { return cwdBusy(py.Dict(a[0]), a[1].(string)) },
		"_ua_ids":         func(a []any) any { return uaIDs(py.Dict(a[0])) },
		"_next_ua_number": func(a []any) any { return nextUANumber(py.Dict(a[0])) },
		"derive_status":   func(a []any) any { return deriveStatus(py.Dict(a[0]), py.Dict(a[1])) },
		"_work_finished":  func(a []any) any { return workFinished(py.Dict(a[0]), py.Dict(a[1])) },
		"serial_status": func(a []any) any {
			out, err := serialStatus(py.Dict(a[0]), py.Str(a[1]), a[2])
			return orError(out, err)
		},
		"_awaiting_review":       func(a []any) any { return awaitingReview(py.Dict(a[0])) },
		"external_wait":          func(a []any) any { return externalWait(py.Dict(a[0]), py.Dict(a[1])) },
		"_validate_artifact":     func(a []any) any { cwds, _ := a[2].([]any); return py.List(validateArtifact(py.Str(a[0]), a[1], cwds)) },
		"_validate_last_report":  func(a []any) any { return py.List(validateLastReport(py.Str(a[0]), a[1])) },
		"_criterion_problem":     func(a []any) any { return criterionProblem(a[0]) },
		"_no_result_ids":         func(a []any) any { return py.List(sortedKeys(noResultIDs(py.Dict(a[0])))) },
		"task_branches":          func(a []any) any { return taskBranches(py.Dict(a[0])) },
		"_worker_branch":         func(a []any) any { return indexOr(workerBranch(py.Dict(a[0]), py.Dict(a[1]))) },
		"_delivery_artifacts_ok": func(a []any) any { return deliveryArtifactsOK(a[0], py.Dict(a[1])) },
		"_pr_comment_watch_errors": func(a []any) any {
			return py.List(prCommentWatchErrors(py.Dict(a[0])))
		},
		"_pr_ci_errors":             func(a []any) any { return py.List(prCIErrors(py.Dict(a[0]))) },
		"_pr_conflict_errors":       func(a []any) any { return py.List(prConflictErrors(py.Dict(a[0]))) },
		"manager_handle":            func(a []any) any { return managerHandle(py.Dict(a[0])) },
		"validate":                  func(a []any) any { return py.List(validate(a[0], compareRelief(a[1]))) },
		"_is_push_decision":         func(a []any) any { return isPushDecision(a[0], py.Dict(a[1])) },
		"_pushed_at_head":           func(a []any) any { return pushedAtHead(py.Dict(a[0]), py.Dict(a[1])) },
		"_consent_request_errors":   func(a []any) any { return py.List(consentRequestErrors(py.Dict(a[0]), py.Dict(a[1]))) },
		"note_lang":                 func(a []any) any { return noteLang(a[0]) },
		"waiting_start_description": func(a []any) any { return waitingStartDescription(a[0], py.Str(a[1])) },
		"_is_waiting_start":         func(a []any) any { return isWaitingStart(py.Dict(a[0]), a[1]) },
		"next_state":                func(a []any) any { out, err := nextState(a[0], a[1], py.Str(a[2])); return orError(out, err) },
		"digest": func(a []any) any {
			limit, _ := py.ToInt(a[2])
			return digest(py.Dict(a[0]), a[1].(string), limit, a[3], a[4])
		},
		"parse_report": func(a []any) any { return parseReport(a[0].(string), a[1], a[2], py.Truthy(a[3])) },
		"parse_follow_ups": func(a []any) any {
			rules, errs := parseFollowUps(a[0].(string))
			return withLines(rules, errs)
		},
		"parse_merge_ready": func(a []any) any {
			rules, errs := parseMergeReady(a[0].(string))
			return withLines(rules, errs)
		},
		"merge_ready_rule": func(a []any) any { return mergeReadyRule(py.Dict(a[0]), a[1]) },
		"pr_status":        func(a []any) any { return prStatus(py.Dict(a[0]), py.Dict(a[1])) },
		"name_prefix":      func(a []any) any { out, err := namePrefix(a[0].(string)); return orError(out, err) },
		"own_terminals": func(a []any) any {
			if a[1] == "" {
				return a[0]
			}
			return ownTerminals(py.Items(a[0]), py.Str(a[1]))
		},
		"default_locations": func(a []any) any {
			defaults, out := defaultLocations(a[0].(string)), py.NewObject()
			for _, key := range locationKeys {
				out.Set(key, defaults[key])
			}
			return out
		},
		"add_missing_locations": func(a []any) any {
			out, err := addMissingLocations(a[0].(string), a[1].(string))
			return orError(out, err)
		},
		"parse_herdr": func(a []any) any {
			values, errs := parseHerdr(a[0].(string))
			return withLines(values, errs)
		},
		"parse_cloud": func(a []any) any {
			values, errs := parseCloud(a[0].(string))
			return withLines(values, errs)
		},
		"worker_runtime": func(a []any) any {
			next := replay(a[5])
			out, err := workerRuntime(py.Dict(a[0]), py.Dict(a[1]), py.Str(a[2]), py.Dict(a[3]), a[4], func(cwd string) bool {
				answer, _ := next(cwd)
				return py.Truthy(answer)
			})
			return orError(out, err)
		},
		"default_herdr": func(a []any) any { shims, _ := a[1].(string); return defaultHerdr(a[0], shims) },
		"add_missing_herdr": func(a []any) any {
			shims, _ := a[2].(string)
			out, err := addMissingHerdr(a[0].(string), a[1], shims)
			return orError(out, err)
		},
	})
}
