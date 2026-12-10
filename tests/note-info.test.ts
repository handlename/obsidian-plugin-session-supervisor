import { describe, expect, it } from "vitest";
import { noteActions, noteArtifacts } from "../src/note-info";

const note = `---
task_id: T-0001
---

## 概要

### not an action

## アクション

### [UA-0240] @user Decide whether to push

<!-- sv ask answer since=2026-11-11T22:40:00+09:00 -->

#### やりとり

- [ ] push する

### @agent docs/ も見る

> [!done]- 完了 (1)
> - [UA-0238] @user 作業場所を教えてください <!-- sv ask answer since=2026-11-11T22:10:00+09:00 done=2026-11-11T22:15:00+09:00 r901 -->
>     > どのリポジトリですか。

## 成果物

<!-- state_tool が書く行です。 -->
- repo-a claude/fix <!-- sv-art {"n":1,"g":1,"kind":"branch","ref":"/r#claude/fix"} --> ^sv-art-1
  - w-0001 の作業ブランチ
- repo-a 25d8139 <!-- sv-art {"n":2,"g":1,"kind":"commit","url":"https://github.com/o/r/commit/25d8139"} --> ^sv-art-2
[repo-a#38](https://github.com/o/r/pull/38) Open · CI 成功 <!-- sv-art {"n":3,"g":1,"kind":"pr","url":"https://github.com/o/r/pull/38"} --> ^sv-art-3
- \`out/report.md\` <!-- sv-art {"n":4,"g":2,"kind":"file","path":"out/report.md"} --> ^sv-art-4
- [pr \\[draft\\]](https://example.com/x) 手で書いた行
- 説明 https://example.com/y
- [doc https://claude.ai/artifact/abc](https://claude.ai/artifact/abc) <!-- sv-art {"n":5,"g":3,"kind":"doc","url":"https://claude.ai/artifact/abc"} --> ^sv-art-5
  - w-0002 の調査レポート

## 完了報告

- not an artifact
`;

describe("noteArtifacts", () => {
	it("reads the rows of 成果物 with their links and descriptions, leaving out work branches and commits", () => {
		expect(noteArtifacts(note)).toEqual([
			{
				text: "repo-a#38 Open · CI 成功",
				url: "https://github.com/o/r/pull/38",
				desc: [],
			},
			{ text: "out/report.md", url: null, desc: [] },
			{
				text: "pr [draft] 手で書いた行",
				url: "https://example.com/x",
				desc: [],
			},
			{
				text: "説明 https://example.com/y",
				url: "https://example.com/y",
				desc: [],
			},
			{
				text: "doc https://claude.ai/artifact/abc",
				url: "https://claude.ai/artifact/abc",
				desc: ["w-0002 の調査レポート"],
			},
		]);
	});

	it("is empty without the section", () => {
		expect(noteArtifacts("## 概要\n\n- x\n")).toEqual([]);
	});
});

describe("noteActions", () => {
	it("reads open and done items with their lines", () => {
		const lines = note.split("\n");
		const actions = noteActions(note);
		expect(actions).toEqual([
			{
				id: "UA-0240",
				who: "@user",
				title: "Decide whether to push",
				line: 10,
				done: false,
			},
			{ id: "", who: "@agent", title: "docs/ も見る", line: 18, done: false },
			{
				id: "UA-0238",
				who: "@user",
				title: "作業場所を教えてください",
				line: 21,
				done: true,
			},
		]);
		for (const a of actions) expect(lines[a.line]).toContain(a.title);
	});
});
