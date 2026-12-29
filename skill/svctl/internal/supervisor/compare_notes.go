//go:build compare

package supervisor

import (
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func init() {
	addFunctions(map[string]func(a []any) any{
		"clone_url_parts": func(a []any) any {
			if parts := cloneURLParts(a[0].(string)); parts != nil {
				return py.List(parts)
			}
			return nil
		},
		"parse_frontmatter": func(a []any) any {
			props, body, errors := parseFrontmatter(a[0].(string))
			return []any{props, body, py.List(errors)}
		},
		"set_props": func(a []any) any { return orError(setProps(a[0].(string), a[1].(*Obj))) },
		"note_kind": func(a []any) any { return noteKind(a[0].(*Obj)) },
		"new_note_text": func(a []any) any {
			var tags []string
			if a[12] != nil {
				tags = py.Strings(a[12])
			}
			return orError(newNoteText(a[0], a[1], a[2], a[3], a[4], a[5].(string), a[6], a[7], a[8], a[9], a[10], a[11], tags))
		},
		"parse_sections":  func(a []any) any { return parseSections(a[0].(string)) },
		"done_criteria":   func(a []any) any { return py.List(doneCriteria(a[0])) },
		"criteria_not_in": func(a []any) any { return py.List(criteriaNotIn(a[0], a[1])) },
		"_push_only":      func(a []any) any { return pushOnly(a[0].(*Obj)) },
		"criteria_check": func(a []any) any {
			subtasks, _ := a[5].([]any)
			if out := criteriaCheck(a[0], a[1].(*Obj), a[2].(*Obj), a[3].(*Obj), a[4].([]any), subtasks); out != nil {
				return out
			}
			return nil
		},
		"parse_user_actions": func(a []any) any { return parseUserActions(a[0]) },
		"ua_open":            func(a []any) any { return uaOpen(a[0].(*Obj)) },
		"parse_subtasks":     func(a []any) any { return parseSubtasks(a[0]) },
		"subtask_progress":   func(a []any) any { return subtaskProgress(a[0].(string)) },
		"render_ua_block":    func(a []any) any { return py.List(renderUABlock(a[0].(*Obj))) },
		"_art_text":          func(a []any) any { return artText(a[0].(*Obj)) },
		"pr_status_text":     func(a []any) any { return prStatusText(a[0].(*Obj)) },
		"_art_errors":        func(a []any) any { return py.List(artErrors(a[0])) },
		"_pr_status_errors":  func(a []any) any { return py.List(prStatusErrors(a[0], a[1])) },
		"render_artifact_line": func(a []any) any {
			return renderArtifactLine(a[0].(*Obj))
		},
		"parse_artifacts": func(a []any) any {
			items, problems := parseArtifacts(a[0])
			return []any{items, py.List(problems)}
		},
		"artifacts_view":   func(a []any) any { return artifactsView(a[0].([]any), a[1]) },
		"art_sha":          func(a []any) any { return artSHA(a[0].([]any)) },
		"_hidden_sections": func(a []any) any { return py.List(hiddenSections(a[0].(string), a[1].(string))) },
		"_has_block":       func(a []any) any { return hasBlock(py.Strings(a[0]), a[1].(string)) },
		"_knowledge_errors": func(a []any) any {
			return knowledgeErrors(a[0])
		},
		"note_summary":         func(a []any) any { return orError(noteSummary(a[0])) },
		"escape_comment_marks": func(a []any) any { return escapeCommentMarks(a[0]) },
		"apply_note_ops": func(a []any) any {
			text, ids, problems, err := applyNoteOps(a[0].(string), a[1].([]any), a[2].(string), a[3])
			return orError([]any{text, py.List(ids), py.List(problems)}, err)
		},
		"_note_view": func(a []any) any {
			note := noteView(a[0].(string))
			return []any{note.props, note.sections, note.items}
		},
		"_request_text": func(a []any) any { return requestText(a[0]) },
		"join_view":     func(a []any) any { return joinView(a[0].(*Obj), a[1].(*Obj)) },
		"_ua_add_op":    func(a []any) any { return uaAddOp(a[0], a[1].(*Obj)) },
		"split_view": func(a []any) any {
			ops, _ := a[2].(*Obj)
			state, all, err := splitView(a[0].(*Obj), a[1].(*Obj), ops)
			return orError([]any{state, all}, err)
		},
	})
}
