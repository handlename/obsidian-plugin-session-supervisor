//go:build compare

package supervisor

import (
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func init() {
	text := func(v any) string { s, _ := v.(string); return s }
	obj := func(v any) *Obj { o, _ := v.(*Obj); return o }
	list := func(v any) []any { l, _ := v.([]any); return l }
	result := func(v any, err error) any {
		if err != nil {
			return compareError(err)
		}
		return v
	}
	indexed := func(texts, uids *Obj) []any { return []any{texts, uids} }
	// task_cost and agent_cost_changes read CLAUDE_CONFIG_DIR, which the tests change for commands only: commit compares them.
	addFunctions(map[string]func(a []any) any{
		"_runtime_shape_errors": func(a []any) any { return py.List(runtimeShapeErrors(text(a[0]), obj(a[1]))) },
		"_removed_form_errors":  func(a []any) any { return py.List(removedFormErrors(obj(a[0]))) },
		"_storage_errors":       func(a []any) any { return py.List(storageErrors(obj(a[0]), obj(a[1]))) },
		"note_props": func(a []any) any {
			pair, ok := noteProps(text(a[0]), obj(a[1]), obj(a[2]))
			if !ok {
				return nil
			}
			return []any{pair[0], py.Or(pair[1], nil)}
		},
		"id_props":        func(a []any) any { return idProps(obj(a[0])) },
		"_id_changes":     func(a []any) any { return idChanges(text(a[0]), obj(a[1])) },
		"user_transition": func(a []any) any { return userTransition(obj(a[0]), obj(a[1]), obj(a[2])) },
		"artifact_needs":  func(a []any) any { return py.List(artifactNeeds(obj(a[0]), list(a[1]), list(a[2]))) },
		"_text_sha":       func(a []any) any { return textSHA(text(a[0])) },
		"note_values":     func(a []any) any { return objOrNil(noteValues(text(a[0]))) },
		"doc_changes":     func(a []any) any { return py.List(docChanges(obj(a[0]), obj(a[1]))) },
		"_pair":           func(a []any) any { pair := pairOf(obj(a[0])); return pair[:] },
		"journal_reflected": func(a []any) any {
			return journalReflected(a[0], obj(a[1]), a[2])
		},
		"number_note_ops": func(a []any) any { return result(numberNoteOps(obj(a[0]), toInt(a[1]), obj(a[2]))) },
		"_free_uid": func(a []any) any {
			t, err := py.FromISO(text(a[0]))
			if err != nil {
				return compareError(err)
			}
			taken := map[string]bool{}
			for _, uid := range list(a[1]) {
				taken[text(uid)] = true
			}
			return freeUID(t, taken)
		},
		"_pr_urls": func(a []any) any { return py.List(prURLs(obj(a[0]))) },
		"new_pr_urls": func(a []any) any {
			out := []any{}
			for _, found := range newPRURLs(obj(a[0]), obj(a[1])) {
				out = append(out, py.List(found[:]))
			}
			return out
		},
		"follow_up_label": func(a []any) any { return followUpLabel(obj(a[0]), text(a[1])) },
		"follow_up_actions": func(a []any) any {
			actions, err := followUpActions(obj(a[0]), a[1], text(a[2]), list(a[3]), text(a[4]), py.Truthy(a[5]))
			return result(actions, err)
		},
		"vault_locations": func(a []any) any {
			vault, dashboard, templates, err := vaultLocations(text(a[0]))
			return result([]any{vault, dashboard, templates}, err)
		},
		"notes_root": func(a []any) any {
			notes, root, reference, err := notesRoot(text(a[0]))
			return result([]any{notes, root, reference}, err)
		},
		"_vault_index": func(a []any) any {
			notes, texts, uids, err := vaultIndex(text(a[0]))
			return result([]any{notes, objOrNil(texts), objOrNil(uids)}, err)
		},
		"_new_note_path": func(a []any) any { return newNotePath(text(a[0])) },
		"_index_vault":   func(a []any) any { return indexed(indexVault(text(a[0]), text(a[1]), text(a[2]))) },
		"_notes_by_uid":  func(a []any) any { return notesByUID(obj(a[0]), obj(a[1])) },
		"_load_view": func(a []any) any {
			view, err := loadView(text(a[0]), py.Truthy(a[1]))
			return result(objOrNil(view), err)
		},
		"_unreflected": func(a []any) any {
			out := []any{}
			for _, entry := range unreflected(obj(a[0]), obj(a[1]), obj(a[2])) {
				out = append(out, entry)
			}
			return out
		},
		"_pending_entries": func(a []any) any { return pendingEntries(obj(a[0]), obj(a[1]), obj(a[2])) },
		"_ops_arg": func(a []any) any {
			ops, err := opsArg(a[0])
			return result(objOrNil(ops), err)
		},
		"_numbered_ops": func(a []any) any { return result(numberedOps(obj(a[0]), obj(a[1]), obj(a[2]), obj(a[3]))) },
		"project_tags":  func(a []any) any { return py.List(projectTags(a[0])) },
		"_fill_parent_titles": func(a []any) any {
			fillParentTitles(obj(a[0]), obj(a[1]))
			return nil
		},
		"parse_note_props": func(a []any) any {
			props, errs := parseNoteProps(text(a[0]))
			return []any{props, py.List(errs)}
		},
		"_format_now":  func(a []any) any { return formatNow(text(a[0]), text(a[1])) },
		"_date_props":  func(a []any) any { return dateProps(text(a[0]), text(a[1]), obj(a[2])) },
		"_reset_props": func(a []any) any { return resetProps(obj(a[0]), obj(a[1])) },
		"_just_started": func(a []any) any {
			return justStarted(text(a[0]), obj(a[1]), obj(a[2]), obj(a[3]))
		},
		"request_cost": func(a []any) any {
			if usd, ok := requestCost(obj(a[0])); ok {
				return usd
			}
			return nil
		},
		"session_cost": func(a []any) any {
			usd, estimated, gap, err := sessionCost(text(a[0]))
			if gap != nil {
				return []any{nil, []any{gap.reason, gap.model}}
			}
			return result([]any{usd, estimated}, err)
		},
		"_require_v3": func(a []any) any { return result(nil, requireV3(a[0], text(a[1]))) },
		"_ua_summary": func(a []any) any { return uaSummary(obj(a[0])) },
		"_ua_brief":   func(a []any) any { return uaBrief(obj(a[0])) },
		"_scan_ctx": func(a []any) any {
			ctx, needs := scanCtx(text(a[0]), obj(a[1]), obj(a[2]), list(a[3]), py.Truthy(a[4]), py.Truthy(a[5]), list(a[6]))
			return []any{ctx, py.List(needs)}
		},
		"notes_scan": func(a []any) any {
			scan, err := notesScan(obj(a[0]), obj(a[1]), obj(a[2]), a[3])
			return result(objOrNil(scan), err)
		},
		// For throwaway comparisons, not the name of a Python function.
		"sum": func(a []any) any {
			var values []float64
			for _, v := range list(a[0]) {
				values = append(values, toNumber(v))
			}
			return pySum(values)
		},
	})
}
