import { describe, expect, it } from "vitest";
import {
	artifactTarget,
	noteActions,
	noteArtifacts,
	opensInObsidian,
} from "../src/note-info";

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
- \`/w/out/report.md\` <!-- sv-art {"n":4,"g":2,"kind":"file","path":"/w/out/report.md"} --> ^sv-art-4
- [pr \\[draft\\]](https://example.com/x) 手で書いた行
- 説明 https://example.com/y
- [doc https://claude.ai/artifact/abc](https://claude.ai/artifact/abc) <!-- sv-art {"n":5,"g":3,"kind":"doc","url":"https://claude.ai/artifact/abc"} --> ^sv-art-5
  - w-0002 の調査レポート
- [[ex/u1/report.html|https://x の調査 $1]] <!-- sv-art {"n":6,"g":6,"kind":"explainer","path":"old/report.html","label":"https://x の調査 $1"} --> ^sv-art-6

## 完了報告

- not an artifact
`;

describe("noteArtifacts", () => {
	it("reads the rows of 成果物 with their links and descriptions, leaving out work branches and commits", () => {
		expect(noteArtifacts(note)).toEqual([
			{
				text: "repo-a#38 Open · CI 成功",
				badges: [],
				url: "https://github.com/o/r/pull/38",
				path: null,
				desc: [],
			},
			{
				text: "/w/out/report.md",
				badges: [],
				url: null,
				path: "/w/out/report.md",
				desc: [],
			},
			{
				text: "pr [draft] 手で書いた行",
				badges: [],
				url: "https://example.com/x",
				path: null,
				desc: [],
			},
			{
				text: "説明 https://example.com/y",
				badges: [],
				url: "https://example.com/y",
				path: null,
				desc: [],
			},
			{
				text: "doc https://claude.ai/artifact/abc",
				badges: [],
				url: "https://claude.ai/artifact/abc",
				path: null,
				desc: ["w-0002 の調査レポート"],
			},
			{
				text: "https://x の調査 $1",
				badges: [],
				url: null,
				path: "ex/u1/report.html",
				desc: [],
			},
		]);
	});

	it("leads the link of a Markdown explainer page to the page in the vault, with or without its extension", () => {
		for (const link of ["ex/u1/report.md", "ex/u1/report"]) {
			const [row] = noteArtifacts(
				`## 成果物\n\n- [[${link}|調査結果]] <!-- sv-art {"n":1,"g":1,"kind":"explainer","path":"ex/u1/report.md","label":"調査結果"} --> ^sv-art-1\n`,
			);
			expect(row).toEqual({
				text: "調査結果",
				badges: [],
				url: null,
				path: "ex/u1/report.md",
				desc: [],
			});
			expect(row && artifactTarget(row, "/v")).toEqual({
				kind: "vault",
				path: "ex/u1/report.md",
			});
			expect(opensInObsidian(row?.path ?? "")).toBe(true);
		}
	});

	it("takes the status of a pr row out of its text as badges", () => {
		const row = (shown: string, status: object) =>
			noteArtifacts(
				`## 成果物\n\n- [pr o/r#1 Fix a · b](https://github.com/o/r/pull/1)${shown} <!-- sv-art ${JSON.stringify({ n: 1, g: 1, kind: "pr", url: "https://github.com/o/r/pull/1", status })} --> ^sv-art-1\n`,
			).map(({ text, badges }) => ({ text, badges }));
		const status = { state: "open", review: "approved", ci: "success" };
		expect(
			row(" Open · 承認済み · CI 成功 · マージ可能", {
				...status,
				ready: true,
			}),
		).toEqual([
			{
				text: "pr o/r#1 Fix a · b",
				badges: [
					{ text: "Open", status: "open" },
					{ text: "承認済み", status: "approved" },
					{ text: "CI 成功", status: "success" },
					{ text: "マージ可能", status: "ready" },
				],
			},
		]);
		expect(
			row(" Open · 承認済み · CI 成功", { ...status, ready: false })[0]?.badges,
		).toHaveLength(3);
		expect(row(" 手で書いた文", { ...status, ready: false })).toEqual([
			{ text: "pr o/r#1 Fix a · b 手で書いた文", badges: [] },
		]);
	});

	it("is empty without the section", () => {
		expect(noteArtifacts("## 概要\n\n- x\n")).toEqual([]);
	});
});

describe("artifactTarget", () => {
	const item = (url: string | null, path: string | null) => ({
		text: "",
		badges: [],
		url,
		path,
		desc: [],
	});

	it("leads a row with a url to the url", () => {
		expect(artifactTarget(item("https://x/1", null), "/v")).toEqual({
			kind: "url",
			url: "https://x/1",
		});
	});

	it("makes no link of a url that is not http(s)", () => {
		expect(artifactTarget(item("javascript:alert(1)", null), "/v")).toBeNull();
		expect(artifactTarget(item("file:///v/a.md", "/v/a.md"), "/v")).toEqual({
			kind: "vault",
			path: "a.md",
		});
	});

	it("leads a file under the vault to its vault path, and any other file to its absolute path", () => {
		expect(artifactTarget(item(null, "/v/a/b.md"), "/v/")).toEqual({
			kind: "vault",
			path: "a/b.md",
		});
		expect(artifactTarget(item(null, "/vault2/b.md"), "/v")).toEqual({
			kind: "external",
			path: "/vault2/b.md",
		});
		expect(artifactTarget(item(null, "C:\\v\\a.html"), "C:\\v")).toEqual({
			kind: "vault",
			path: "a.html",
		});
		expect(artifactTarget(item(null, "/v/a.md"), null)).toEqual({
			kind: "external",
			path: "/v/a.md",
		});
	});

	it("leads a vault-relative path to the vault, also when the vault's place is unknown", () => {
		for (const base of ["/v", null])
			expect(artifactTarget(item(null, "ex/u1/report.html"), base)).toEqual({
				kind: "vault",
				path: "ex/u1/report.html",
			});
	});

	it("leads nowhere without a url or a path", () => {
		expect(artifactTarget(item(null, null), "/v")).toBeNull();
	});
});

describe("opensInObsidian", () => {
	it("is true for Markdown and HTML only", () => {
		expect(["a.md", "b.HTML", "c.pdf", "d.txt"].map(opensInObsidian)).toEqual([
			true,
			true,
			false,
			false,
		]);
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

	it("reads past a code block, and nothing inside it", () => {
		const text = [
			"## アクション",
			"### [UA-0001] @user 実行してください",
			"```sh",
			"# install",
			"### [UA-0009] @user example",
			"~~~",
			"```",
			"### [UA-0002] @user 選んでください",
			"## 成果物",
		].join("\n");
		expect(noteActions(text).map((a) => [a.id, a.line])).toEqual([
			["UA-0001", 1],
			["UA-0002", 7],
		]);
	});
});
