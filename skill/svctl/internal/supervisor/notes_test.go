package supervisor

import (
	"slices"
	"strings"
	"testing"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const notesNow = "2026-11-10T09:00:00+09:00"

func decodeAny(t *testing.T, text string) any {
	t.Helper()
	v, err := py.Decode(text)
	if err != nil {
		t.Fatalf("%s: %v", text, err)
	}
	return v
}

func same(t *testing.T, name string, got any, want string) {
	t.Helper()
	if text := jsonLine(got); text != want {
		t.Errorf("%s:\n got %s\nwant %s", name, text, want)
	}
}

func TestFrontmatter(t *testing.T) {
	for _, c := range [][3]string{
		{"---\na: 1\nb: \"x\\ny\"\nc: 'it''s'\nd: [a, \"b\"]\ne:\n  - x\n  - null\nf: true\n---\nbody\n", `{"a": "1", "b": "x\ny", "c": "it's", "d": ["a", "b"], "e": ["x", null], "f": true}`, `[]`},
		{"---\r\na: x\r\n--- \r\nbody", `{"a": "x"}`, `[]`},
		{"---\na: x\u2028y\n---\n", `{"a": "x` + "\u2028" + `y"}`, `[]`},
		{"no", `{}`, `["missing frontmatter"]`},
		{"---\na: 1", `{}`, `["frontmatter is not closed"]`},
		{"---\na: 1\na: 2\n- z\nb: {x}\nc: \"\n---\n", `{"a": "1", "b": null, "c": null}`,
			`["frontmatter line 3: duplicate key 'a'", "frontmatter line 4: unsupported '- z'", "frontmatter line 5: unsupported value '{x}'", "frontmatter line 6: invalid quoted value '\"'"]`},
	} {
		props, _, errors := parseFrontmatter(c[0])
		same(t, c[0], props, c[1])
		same(t, c[0], py.List(errors), c[2])
	}
}

func TestSetPropsKeepsOtherBytes(t *testing.T) {
	text := "---\r\n# mine\r\ntitle:  'a'\r\nmy-own: [x,  y]\r\ntags:\r\n  - supervised\r\nstatus: done\r\n---\r\nbody\r\n"
	got, err := setProps(text, py.Obj("status", "waiting", "title", "a", "tags", []any{"supervised"}, "uid", "u", "summary", "あ"))
	want := strings.Replace(strings.Replace(text, "status: done\r\n", "status: \"waiting\"\r\nsummary: \"あ\"\r\n", 1), "title:", "uid: \"u\"\r\ntitle:", 1)
	if err != nil || got != want {
		t.Errorf("got %q, %v\nwant %q", got, err, want)
	}
	if _, err := setProps(text, py.Obj("nope", 1)); err == nil || err.Error() != "unknown note keys ['nope']" {
		t.Error(err)
	}
}

func TestCloneURLParts(t *testing.T) {
	for url, want := range map[string]string{
		"https://github.com/o/r.git/": "github.com o r", "git@github.com:o/r.git": "github.com o r",
		"https://github.com/o/-r": "", "http://github.com/o/r": "", "https://github.com/o/r/x": "",
	} {
		if got := strings.Join(cloneURLParts(url), " "); got != want {
			t.Errorf("%s: %q", url, got)
		}
	}
}

func TestCriteria(t *testing.T) {
	body := "# 見出し\n- [ ] テスト が通る\n  続き\n1. b\n- ---\n```\n- code\n```\nplain\n<!-- - x -->"
	same(t, "criteria", py.List(doneCriteria(body)), `["テスト が通る 続き", "b", "plain"]`)
	// A criterion inside a longer one needs a place of its own.
	same(t, "nested", py.List(criteriaNotIn("- ab\n- abcd", "ＡＢＣＤ abcd")), `["ab"]`)
	same(t, "named", py.List(criteriaNotIn("- ab\n- abcd", "a b と ab\ncd")), `[]`)
	for title, want := range map[string]bool{
		"push feature/x": true, "push feat…/x": true, "push feat...": true, "push …": false, "push feat": false, "fix": false,
	} {
		if got := pushOnly(py.Obj("delivery", "push_pr", "title", title, "branch", "feature/x")); got != want {
			t.Errorf("%s: %v", title, got)
		}
	}
}

func TestCriteriaCheck(t *testing.T) {
	report := decodeAny(t, `{"status": "done", "criteria": [{"text": "- Ａ", "result": "not_met"}, {"text": "z"}]}`).(*Obj)
	task, worker := py.Obj("id", "T-1"), py.Obj("id", "w-1", "task_id", "T-1")
	other := py.Obj("id", "w-2", "task_id", "T-1", "intended_state", "running")
	same(t, "alone", criteriaCheck("- A\n- B", report, task, worker, []any{worker}, nil),
		`{"failures": ["done criterion is reported as not_met: A", "done criterion is not reported in `+"`criteria`"+`: B"], "left_out": [], "unmatched": ["z"]}`)
	same(t, "with another worker", criteriaCheck("- A\n- B", report, task, worker, []any{worker, other}, nil),
		`{"failures": ["done criterion is reported as not_met: A"], "left_out": ["B"], "unmatched": ["z"]}`)
}

const testActions = `### [UA-0001] @user 決めて

<!-- sv ask since=S -->

> [!sv-agent] 2026-11-10 09:00
> どれ?
>

#### やりとり

- [ ] A
B にする
- [x] 完了にする

### @agent 新しい依頼
> 引用

` + "```\n### @agent code\n```" + `

> [!done]- 完了 (1)
> - [AA-0002] @agent old <!-- sv req done=D r4 -->
>     > body
>
>     #### やりとり
> tail`

func TestParseUserActions(t *testing.T) {
	var got []string
	for _, ua := range objects(parseUserActions(testActions)) {
		got = append(got, jsonLine([]any{ua.V("id"), ua.V("assignee"), ua.V("body"), ua.V("answer"), ua.V("done_marked"), ua.V("done_rev")}))
	}
	want := []string{
		`["UA-0001", "user", "どれ?", "B にする\n- [x] 完了にする", true, null]`,
		`[null, "agent", "引用\n\n` + "```\\n### @agent code\\n```" + `", "", false, null]`,
		`["AA-0002", "agent", "body", "", false, 4]`,
	}
	if !slices.Equal(got, want) {
		t.Errorf("got  %s\nwant %s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
}

func TestDisplacedMetaReturnsToItsHeading(t *testing.T) {
	lines := strings.Split("### [UA-0001] @user a\n\n### @agent b\ntext\n<!-- sv ask -->\n\n### [UA-0002] @user c\n\n<!-- sv ask -->", "\n")
	restoreDisplacedMeta(lines, 0, len(lines))
	want := "### [UA-0001] @user a\n\n<!-- sv ask -->\n### @agent b\ntext\n\n### [UA-0002] @user c\n\n<!-- sv ask -->"
	if got := strings.Join(lines, "\n"); got != want {
		t.Errorf("got %q", got)
	}
}

func TestUAErrors(t *testing.T) {
	for _, c := range [][2]string{
		{`{"id": "UA-1", "kind": "ask", "description": "d"}`, `[]`},
		{`{"id": "UA-1", "kind": "req", "description": "a\nb", "body": 1, "url": "a b"}`,
			`["UA-1: a req action takes the AA- prefix", "user action description must be one non-empty line", "user action body must be a string", "url must not contain spaces"]`},
		{`{"id": 3, "kind": "x", "description": "d"}`, `["invalid user action id 3", "user action kind must be one of ['ask', 'auto', 'req']"]`},
	} {
		same(t, c[0], py.List(uaErrors(decodeAny(t, c[0]).(*Obj))), c[1])
	}
}

func TestParseSubtasks(t *testing.T) {
	got := parseSubtasks("- [ ] [ST-0001] @user a (b) (w-0001 abcdef1) \n- [x] c (w-1 ABC)\n  - [ ] child\n- [ ] @agent\n- [ ] @agentx y\n- [ ] (w-1)")
	same(t, "subtasks", got, `[{"id": "ST-0001", "done": false, "assignee": "user", "text": "a (b)", "worker": "w-0001", "commit": "abcdef1"}, `+
		`{"id": null, "done": true, "assignee": "agent", "text": "c (w-1 ABC)", "worker": null, "commit": null}, `+
		`{"id": null, "done": false, "assignee": "agent", "text": "@agentx y", "worker": null, "commit": null}, `+
		`{"id": null, "done": false, "assignee": "agent", "text": "(w-1)", "worker": null, "commit": null}]`)
}

func TestArtifacts(t *testing.T) {
	pr := decodeAny(t, `{"n": 1, "g": 1, "kind": "pr", "url": "https://h/o/r/pull/3?a&b", "ref": "o/r#3", "title": "[x]",
		"status": {"state": "open", "review": "none", "ci": "success", "ready": true}}`).(*Obj)
	line := renderArtifactLine(pr)
	want := `- [pr 3 \[x\]](https://h/o/r/pull/3?a&b) Open · レビューなし · CI 成功 · マージ可能 <!-- sv-art {"n":1,"g":1,"kind":"pr","ref":"o/r#3",` +
		`"url":"https://h/o/r/pull/3?a\u0026b","title":"[x]","status":{"state":"open","review":"none","ci":"success","ready":true}} --> ^sv-art-1`
	if line != want {
		t.Errorf("got  %s\nwant %s", line, want)
	}
	section := line + "\n- <!-- sv-art {\"n\":3,\"g\":1,\"kind\":\"doc\",\"url\":\"http://x\"} -->\n" +
		"- <!-- sv-art {\"n\":3,\"g\":1,\"kind\":\"doc\",\"url\":\"http://y\"} -->\n- <!-- sv-art { -->\n- <!-- sv-art {\"n\":true,\"g\":1,\"kind\":\"doc\",\"url\":\"http://y\"} -->"
	items, problems := parseArtifacts(section)
	same(t, "items", items, "["+jsonLine(pick(pr, artKeys))+"]")
	same(t, "problems", py.List(problems), `["line 4: invalid sv-art JSON", "line 5: n must be a positive integer", "lines 2, 3: duplicate n 3"]`)
}

func TestArtifactsViewDropsIncompleteGroups(t *testing.T) {
	items := decodeAny(t, `[{"n": 4, "g": 2, "kind": "commit", "ref": "c"}, {"n": 3, "g": 2, "kind": "branch", "ref": "b"},
		{"n": 2, "g": 1, "kind": "branch", "ref": "x"}, {"n": 5, "g": 3, "kind": "doc", "url": "u", "r": 1}]`).([]any)
	same(t, "all", artifactsView(items, nil), `[{"kind": "branch", "ref": "b"}, {"kind": "commit", "ref": "c"}, {"kind": "doc", "url": "u"}]`)
	same(t, "from 4", artifactsView(items, 4), `[{"kind": "commit", "ref": "c"}, {"kind": "doc", "url": "u"}]`)
	if artSHA(items) != artSHA([]any{items[3], items[2], items[1], items[0]}) {
		t.Error("the hash depends on the order of the lines")
	}
}

func TestEscapeCommentMarks(t *testing.T) {
	for text, want := range map[string]string{
		"a %% b %%% %":               "a `%%` b `%%%` %",
		"`%%` ``a ` %%`` %%":         "`%%` ``a ` %%`` `%%`",
		"x ```a`` %%":                "x ```a`` `%%`", // the span ends although its marks differ in length
		"<b> </b> <a href=\"x\">":    `\<b\> \</b\> \<a href="x"\>`,
		`\<b> <https://x> <!-- %%`:   "\\<b> <https://x> <!-- `%%`",
		"%%\n> ```\n%% <b>\n```\n<b": "`%%`\n> ```\n%% <b>\n```\n<b",
	} {
		got := escapeCommentMarks(text)
		if got != want {
			t.Errorf("%q:\n got %q\nwant %q", text, got, want)
		}
		if again := escapeCommentMarks(got); again != got {
			t.Errorf("%q is escaped twice: %q", text, again)
		}
	}
}

func TestNoteSummary(t *testing.T) {
	if got, _ := noteSummary(strings.Repeat("あ", 81)); got != strings.Repeat("あ", 79)+"…" {
		t.Errorf("got %q", got)
	}
	if got, _ := noteSummary(" a\n b "); got != "a b" {
		t.Errorf("got %q", got)
	}
}

func apply(t *testing.T, text, ops string) (out string, ids, problems []string) {
	t.Helper()
	out, ids, problems, err := applyNoteOps(text, decodeAny(t, ops).([]any), notesNow, 5)
	if err != nil {
		t.Fatalf("%s: %v", ops, err)
	}
	return out, ids, problems
}

func TestNoteOps(t *testing.T) {
	const head = "---\nuid: u\n---\n"
	for _, c := range []struct{ name, before, ops, after string }{
		{"log", "## ログ\n\n- x\n", `[{"op": "log", "text": "a\nb %%"}]`,
			"## ログ\n\n- x\n- 2026-11-10 09:00 a ^sv-log-r5-0\n    b `%%`\n"},
		{"a missing section goes before the next one", "## 概要\nx\n## ログ\n", `[{"op": "kn_set", "key": "k", "text": "t"}]`,
			"## 概要\nx\n\n## 知見\n\n- t ^sv-kn-k\n\n## ログ\n"},
		{"knowledge is replaced", "## 知見\n- old ^sv-kn-k \n- mine\n", `[{"op": "kn_set", "key": "k", "text": "new"}]`, "## 知見\n- new ^sv-kn-k\n- mine\n"},
		{"knowledge is removed", "## 知見\n- old ^sv-kn-k \n- mine\n", `[{"op": "kn_set", "key": "k", "text": ""}]`, "## 知見\n- mine\n"},
		{"CRLF text stays", "## 概要\r\nx \r\n\r\n## ログ\r\n", `[{"op": "log", "text": "a"}]`,
			"## 概要\r\nx \r\n\r\n## ログ\r\n\n- 2026-11-10 09:00 a ^sv-log-r5-0\n"},
		{"ask", "## アクション\n\nmemo\n", `[{"op": "ua_add", "ua": {"id": "UA-0001", "kind": "ask", "description": "d", "body": "b", "since": "S"}, "options": ["A"]}]`,
			"## アクション\n\nmemo\n\n### [UA-0001] @user d\n\n<!-- sv ask since=S -->\n\n> [!sv-agent]\n> b\n>\n\n#### やりとり\n\n- [ ] A\n- [ ] 完了にする\n\n\n"},
		{"ack", "## アクション\n\n### [UA-0001] @user d\n\n<!-- sv ask -->\n\n#### やりとり\n\n- [ ] A\nyes\n\n\n## 成果物\n", `[{"op": "ua_ack", "id": "UA-0001"}]`,
			"## アクション\n\n> [!done]- 完了 (1)\n> - [UA-0001] @user d <!-- sv ask done=" + notesNow + " r5 -->\n>     #### やりとり\n>\n>     yes\n\n## 成果物\n"},
		{"adopt with a reply", "## アクション\n\n### @agent d\nplease\n", `[{"op": "ua_adopt", "ua": {"id": "AA-0002", "description": "d"}, "reply": "ok"}]`,
			"## アクション\n\n### [AA-0002] @agent d\n\n<!-- sv req since=" + notesNow + " -->\n\nplease\n\n#### やりとり\n\n> [!sv-agent] 2026-11-10 09:00\n> ok\n>\n\n- [ ] 完了にする\n\n\n"},
		{"subtasks", "## サブタスク\n- [ ] a\n", `[{"op": "st_adopt", "st": {"id": "ST-0001", "text": "a"}}, {"op": "st_set", "id": "ST-0001", "done": true, "worker": "w-1", "commit": "abcdef1"}, {"op": "st_add", "st": {"id": "ST-0002", "text": "b", "assignee": "user"}}]`,
			"## サブタスク\n- [x] [ST-0001] a (w-1 abcdef1)\n- [ ] [ST-0002] @user b\n"},
		{"an artifact is linked", "## サブタスク\n- [ ] [ST-0001] a\n\n## 成果物\n",
			`[{"op": "art_add", "items": [{"n": 1, "kind": "doc", "url": "http://x", "label": "L", "st": "ST-0001"}]}]`,
			"## サブタスク\n- [ ] [ST-0001] a\n  - [L](http://x)\n\n## 成果物\n\n- [L](http://x) <!-- sv-art {\"n\":1,\"g\":1,\"kind\":\"doc\",\"url\":\"http://x\",\"label\":\"L\",\"r\":5} --> ^sv-art-1\n"},
		{"an artifact line follows its url", "## サブタスク\n- [ ] a\n  - [L](http://x)\n## 成果物\n- [L](http://x) mine <!-- sv-art {\"n\":1,\"g\":1,\"kind\":\"doc\",\"url\":\"http://x\"} --> z\n",
			`[{"op": "art_set", "n": 1, "fields": {"url": "http://y", "desc": "d"}}]`,
			"## サブタスク\n- [ ] a\n  - [L](http://y)\n## 成果物\n- [L](http://y) mine <!-- sv-art {\"n\":1,\"g\":1,\"kind\":\"doc\",\"url\":\"http://y\",\"r\":5} --> z\n  - d\n"},
		{"a group is replaced", "## サブタスク\n- [ ] [ST-0001] a\n  - [L](http://x)\n## 成果物\n- [L](http://x) <!-- sv-art {\"n\":1,\"g\":1,\"kind\":\"doc\",\"url\":\"http://x\"} -->\n  - desc\nmine\n",
			`[{"op": "art_replace_group", "g": 1, "items": [{"n": 2, "kind": "doc", "url": "http://z", "label": "M"}]}]`,
			"## サブタスク\n- [ ] [ST-0001] a\n## 成果物\n- [M](http://z) <!-- sv-art {\"n\":2,\"g\":1,\"kind\":\"doc\",\"url\":\"http://z\",\"label\":\"M\",\"r\":5} --> ^sv-art-2\nmine\n"},
		{"report", "## 完了報告\nold\n## ログ\n", `[{"op": "report_set", "text": "\nnew\n"}]`, "## 完了報告\n\nnew\n\n## ログ\n"},
	} {
		got, _, problems := apply(t, head+c.before, c.ops)
		if got != head+c.after || problems != nil {
			t.Errorf("%s: %q\n got %q\nwant %q", c.name, problems, got, head+c.after)
		}
		if again, ids, _ := apply(t, got, c.ops); again != got && c.name != "adopt with a reply" || ids != nil {
			t.Errorf("%s: applied again: %q %q", c.name, ids, again)
		}
	}
}

func TestNoteOpsRefusals(t *testing.T) {
	for _, c := range [][3]string{
		{"", `{"op": "x"}`, "unknown note op 'x'"},
		{"```\n", `{"op": "log", "text": "a"}`, "`## ログ` cannot be written: an unclosed code fence or `<!--` in the note hides it"},
		{"", `{"op": "report_set", "text": "# a"}`, "report_set: text must not contain # or ## headings"},
		{"", `{"op": "art_add", "items": [{"n": 1, "kind": "commit", "ref": "x"}]}`, "art_add: commit is no artifact; record work branches in task.branches"},
		{"", `{"op": "st_add", "st": {"id": "ST-1", "text": "a", "commit": "abcdef1"}}`, "st_add ST-1: a commit needs the worker that made it"},
	} {
		_, _, _, err := applyNoteOps(c[0], []any{decodeAny(t, c[1])}, notesNow, 1)
		if err == nil || err.Error() != c[2] {
			t.Errorf("%s: %v", c[1], err)
		}
	}
	_, _, problems := apply(t, "## アクション\n", `[{"op": "ua_ack", "id": "UA-0009"}, {"op": "st_set", "id": "ST-0009"}, {"op": "art_set", "n": 4}]`)
	same(t, "problems", py.List(problems), `["ua_ack UA-0009: item not found", "st_set ST-0009: subtask not found", "art_set 4: artifact line not found"]`)
}

func TestNewNoteText(t *testing.T) {
	got, err := newNoteText("u", "t", "task", "backlog", "agent", notesNow, "req", "p", nil, "chat\n", nil, "A|B", []string{"#x"})
	want := "---\nuid: \"u\"\ntitle: \"t\"\npara: \"Project\"\naliases: []\ncreated_at: 2026-11-10 09:00:00\narchived_at: null\n" +
		"tags: [\"supervised\",\"x\"]\nstart_date: null\ndue_date: null\npending_until: null\nstarted_at: null\ncompleted_at: null\n" +
		"agent_cost: null\nstatus: \"backlog\"\nassignee: \"agent\"\nsummary: null\nparent: \"[[p|A B]]\"\n---\n" +
		"## 概要\n\nreq\n\n> [!quote]- 依頼の原文\n> chat\n\n## 完了条件\n\n"
	if err != nil || !strings.HasPrefix(got, want) {
		t.Errorf("%v\n got %q\nwant %q", err, got, want)
	}
	if strings.Contains(got, "## 知見") {
		t.Error("a task note has no 知見")
	}
}

func TestReviewPRs(t *testing.T) {
	pr := func(n int, status string) any {
		return py.Obj("n", n, "kind", "pr", "ref", "o/r#3", "status", decodeAny(t, status))
	}
	waiting := pr(1, `{"state": "open", "review": "review_required", "ci": "pending"}`)
	same(t, "waiting", reviewPRs([]any{waiting, pr(2, `{"state": "open", "review": "none", "ci": "none", "ready": false}`)}), `["3", "3"]`)
	same(t, "with a draft", reviewPRs([]any{waiting, pr(2, `{"state": "draft"}`)}), `[]`)
	same(t, "ready", reviewPRs([]any{pr(2, `{"state": "open", "review": "none", "ci": "none", "ready": true}`)}), `[]`)
}

func TestJoinAndSplitView(t *testing.T) {
	state := decodeAny(t, `{"schema_version": 3, "supervisor": {}, "projects": [], "workers": [], "history": [],
		"tasks": [{"id": "T-0001", "uid": "u", "note": "n.md", "worker_ids": []}]}`).(*Obj)
	note := "---\ntitle: X\n---\n## 概要\nreq\n## サブタスク\n- [ ] [ST-0007] s\n## アクション\n" + testActions
	view := joinView(state, py.Obj("u", note))
	task := view.L("tasks")[0].(*Obj)
	same(t, "task", []any{task.V("title"), task.V("request"), task.V("status"), task.V("user_actions"), view.O("supervisor").V("last_action_number")},
		`["X", "req", "needs_user", [{"id": "UA-0001", "description": "決めて", "since": "S"}], 7]`)
	after := py.DeepCopy(view).(*Obj)
	after.L("tasks")[0].(*Obj).Set("user_actions", decodeAny(t, `[{"id": "UA-0008", "description": "d", "needs_answer": true,
		"follow_up": {"rule": "r", "url": "U", "close_on": "pr_closed"}}]`))
	back, ops, err := splitView(view, after, nil)
	if err != nil {
		t.Fatal(err)
	}
	same(t, "ops", ops, `{"u": [{"op": "ua_add", "ua": {"id": "UA-0008", "description": "d", "kind": "auto", "detector": "pr_closed", `+
		`"answer_required": true, "rule": "r", "url": "U"}}, {"op": "ua_ack", "id": "UA-0001"}]}`)
	same(t, "task of the state", back.L("tasks")[0], `{"id": "T-0001", "uid": "u", "note": "n.md", "worker_ids": [], "last_artifact_number": 0}`)
	same(t, "number", back.O("supervisor").V("last_action_number"), `8`)
}
