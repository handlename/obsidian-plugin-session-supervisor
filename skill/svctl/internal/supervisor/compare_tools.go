//go:build compare

package supervisor

import "github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"

func init() {
	text := func(v any) string { s, _ := v.(string); return s }
	orNone := func(s string) any { return py.Or(s, nil) }
	result := func(v any, err error) any {
		if err != nil {
			return compareError(err)
		}
		return v
	}
	strings := func(values map[string]string) any {
		out := py.NewObject()
		for k, v := range values {
			out.Set(k, v)
		}
		return out
	}
	addFunctions(map[string]func(a []any) any{
		"_inside_git":           func(a []any) any { return insideGit(text(a[0])) },
		"project_tasks_section": func(a []any) any { return kanbanSection(text(a[0])) },
		"dashboard_note":        func(a []any) any { return dashboardText(text(a[0]), text(a[1]), text(a[2])) },
		"outdated_kanbans":      func(a []any) any { return orNone(outdatedKanbans(text(a[0]))) },
		"migrated_project_note": func(a []any) any { return migratedProjectNote(text(a[0])) },
		"guard_hook_command":    func(a []any) any { return guardHookCommand(text(a[0]), text(a[1]), text(a[2])) },
		"_read_settings": func(a []any) any {
			settings, err := readSettings(text(a[0]), py.Strings(a[1]), text(a[2]))
			return result(settings, err)
		},
		"_dir_locations": func(a []any) any {
			values, err := dirLocations(text(a[0]))
			return result(strings(values), err)
		},
		"worker_rules": func(a []any) any {
			rules, err := workerRules(py.Dict(a[0]), text(a[1]), text(a[2]), text(a[3]))
			return result(rules, err)
		},
		"advisor_brief": func(a []any) any {
			brief, err := advisorBrief(text(a[0]))
			return result(brief, err)
		},
		"_locations_for": func(a []any) any {
			roots, dir, err := locationsFor(text(a[0]))
			if err != nil {
				return compareError(err)
			}
			mdText, err := claudeMDText(text(a[0]))
			values, _ := parseLocations(mdText)
			out := py.NewObject()
			for key, root := range roots {
				_, set := values[key]
				out.Set(key, []any{root, !set})
			}
			return result([]any{out, dir}, err)
		},
		"_check_candidate_path": func(a []any) any { return result(nil, checkCandidatePath(text(a[0]), text(a[1]))) },
		"_read_merge_ready_rules": func(a []any) any {
			return readMergeReadyRules(text(a[0]))
		},
		"_read_follow_up_rules": func(a []any) any {
			rules, err := readFollowUpRules(text(a[0]))
			return result(emptyIfNil(rules), err)
		},
		"observe_target": func(a []any) any {
			target, err := observeTarget(text(a[0]), py.Strings(a[1]))
			return result(target, err)
		},
		"observe_facts": func(a []any) any {
			facts, problems, err := observeFacts(text(a[0]), py.Dict(a[1]), replayRun(a[2]))
			return result([]any{facts, problems}, err)
		},
		"chat_entries": func(a []any) any {
			entries, warnings := chatEntries(text(a[0]))
			out := []any{}
			for _, e := range entries {
				out = append(out, e)
			}
			return []any{out, py.List(warnings)}
		},
		"_pending_chat": func(a []any) any {
			entries, warnings, err := pendingChat(text(a[0]))
			return result([]any{entries, py.List(warnings)}, err)
		},
		"resolve_wikilinks": func(a []any) any { return resolveWikilinks(text(a[0]), text(a[1])) },
		"template_errors":   func(a []any) any { return py.List(templateErrors(text(a[0]), text(a[1]))) },
		"attach_name_error": func(a []any) any { return orNone(attachNameError(text(a[0]))) },
		"plugin_folder": func(a []any) any {
			folder, err := pluginFolder(text(a[0]), text(a[1]), text(a[2]))
			return result(orNone(folder), err)
		},
	})
}
