package supervisor

import (
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// What svctl and the plugin (src/) must agree on. The plugin's tests read the same files.
const fixtures = "../../../tests/fixtures/"

func readFixture(t *testing.T, path string) any {
	t.Helper()
	text, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return decodeAny(t, string(text))
}

// Every move that the plugin offers is classified by notes-scan as the case says.
func TestMoves(t *testing.T) {
	moves := objects(readFixture(t, "../../../../src/moves.json").([]any))
	pair := func(v string) *Obj {
		status, assignee, _ := strings.Cut(v, "/")
		return py.Obj("status", status, "assignee", assignee, "ua_sha", "", "art_sha", "")
	}
	covered := map[string]bool{}
	for _, c := range objects(readFixture(t, fixtures+"move-events.json").([]any)) {
		ctx, from := c.O("ctx"), c.S("from")
		tracked := py.Truthy(ctx.V("tracked"))
		var offered []int
		for i, m := range moves {
			if m.S("kind") == c.S("kind") && m.S("label") == c.S("label") && slices.Contains(m.L("from"), any(from)) &&
				(m.V("tracked") == nil || m.V("tracked") == tracked) && (m.V("when") == nil || py.Truthy(ctx.V(m.S("when")))) {
				offered = append(offered, i)
			}
		}
		if len(offered) != 1 {
			t.Errorf("%s %s from %s: %d moves", c.S("kind"), c.S("label"), from, len(offered))
			continue
		}
		covered[py.ReprV(offered[0])+from] = true
		var seen *Obj
		if tracked {
			seen = pair(from)
			ctx.Set("kind", c.S("kind"))
		}
		got := userTransition(seen, pair(moves[offered[0]].S("to")), ctx).(*Obj)
		if got.S("event") != c.S("event") || py.ReprV(got.V("row")) != py.ReprV(c.V("row")) {
			t.Errorf("%s %s from %s: %s %s, want %s %s", c.S("kind"), c.S("label"), from, got.S("event"), py.ReprV(got.V("row")), c.S("event"), py.ReprV(c.V("row")))
		}
	}
	for i, m := range moves {
		for _, from := range m.L("from") {
			if !covered[py.ReprV(i)+from.(string)] {
				t.Errorf("no case for %s from %s", m.S("label"), from)
			}
		}
	}
}

// The notes that the guards of the plugin's moves read (tests/moves.test.ts).
func TestGeneratedNotes(t *testing.T) {
	const ask, done = `{"id": "UA-0001", "kind": "ask", "description": "どちらにしますか"}`,
		`{"id": "UA-0002", "kind": "auto", "detector": "task_done", "description": "完了を確認してください"}`
	proposal := func(text string) string {
		return `[{"op": "ua_add", "ua": {"id": "UA-0004", "kind": "ask", "description": "` + text + `: 終わりました"}}]`
	}
	for name, ops := range map[string]string{
		"task-ua-open":             `[{"op": "ua_add", "ua": ` + ask + `}]`,
		"task-nothing-open":        `[]`,
		"task-done-only":           `[{"op": "ua_add", "ua": ` + done + `}]`,
		"task-done-st-unchecked":   `[{"op": "ua_add", "ua": ` + done + `}, {"op": "st_add", "st": {"id": "ST-0003", "assignee": "agent", "text": "テストを書く"}}]`,
		"project-done-proposed-ja": proposal("プロジェクトの完了を確認してください"),
		"project-done-proposed-en": proposal("Confirm that the project is done"),
		"project-open":             `[{"op": "ua_add", "ua": ` + ask + `}]`,
	} {
		const now = "2026-11-10T09:00:00+09:00"
		kind, _, _ := strings.Cut(name, "-")
		text, err := newNoteText("20261110_090000", "t", kind, "in progress", "user", now, "", nil, nil, nil, nil, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		id := map[string]string{"task": "T-1", "project": "P-1"}[kind]
		if text, err = setProps(text, py.Obj(kind+"_id", id)); err != nil {
			t.Fatal(err)
		}
		text, _, problems, err := applyNoteOps(text, decodeAny(t, ops).([]any), now, 1)
		if err != nil || len(problems) > 0 {
			t.Fatal(err, problems)
		}
		if want, _ := os.ReadFile(fixtures + "notes-gen/" + name + ".md"); text != string(want) {
			t.Errorf("%s: got\n%s\nwant\n%s", name, text, want)
		}
	}
}

func TestDashboards(t *testing.T) {
	for name, got := range map[string]string{
		"default":     dashboardText("_templates", "", waitsShared),
		"root":        dashboardText("_templates", "supervisor/work", waitsShared),
		"notemplates": dashboardText("", "", waitsShared),
	} {
		if want, _ := os.ReadFile(fixtures + "dashboard-" + name + ".md"); got != string(want) {
			t.Errorf("%s: got\n%s\nwant\n%s", name, got, want)
		}
	}
}
