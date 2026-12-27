import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
	availableMoves,
	CANCEL_REASON_SECTION,
	guards,
	HOLD_REASON_SECTION,
	noteBody,
	reasonOf,
	withReason,
} from "../src/moves";

const DIR = "skill/tests/fixtures/notes-gen";
const expected: Record<
	string,
	{ kind: "task" | "project"; tracked: boolean; flags: Record<string, boolean> }
> = JSON.parse(readFileSync(`${DIR}/expected.json`, "utf8"));
const body = (name: string) =>
	noteBody(readFileSync(`${DIR}/${name}.md`, "utf8"));

describe("guards", () => {
	it.each(Object.entries(expected))("%s", (name, exp) => {
		const got = guards(body(name), exp.tracked);
		for (const [flag, value] of Object.entries(exp.flags)) {
			expect([flag, got[flag as keyof typeof got]]).toEqual([flag, value]);
		}
	});

	it("are all false on an untracked note", () => {
		expect(Object.values(guards(body("task-done-only"), false))).toEqual([
			false,
			false,
			false,
			false,
		]);
	});
});

describe("availableMoves", () => {
	const labels = (
		name: string,
		status: string,
		assignee: string,
		tracked = true,
	) =>
		availableMoves({
			kind: expected[name]?.kind ?? "task",
			tracked,
			status,
			assignee,
			body: body(name),
		}).map((m) => `${m.label}(${m.to})`);

	it("offers the completion ask only when the task waits for it", () => {
		expect(labels("task-done-only", "in progress", "user")).toContain(
			"完了確認(done/user)",
		);
		expect(labels("task-ua-open", "in progress", "user")).toContain(
			"完了にする(残りの作業は取り消し)(done/user)",
		);
		expect(labels("task-ua-open", "in progress", "user")).not.toContain(
			"完了確認(done/user)",
		);
		expect(labels("task-nothing-open", "waiting", "external")).toContain(
			"完了にする(残りの作業は取り消し)(done/user)",
		);
	});

	it("offers to reject a proposed project completion", () => {
		expect(labels("project-done-proposed-ja", "in progress", "user")).toEqual(
			expect.arrayContaining([
				"完了を差し戻す(in progress/agent)",
				"完了確認(done/user)",
			]),
		);
		expect(labels("project-open", "in progress", "user")).toContain(
			"完了(done/user)",
		);
	});

	it("offers to wait for someone else, and to end that wait", () => {
		expect(labels("task-ua-open", "in progress", "user")).toContain(
			"外部の対応待ちにする(waiting/external)",
		);
		expect(labels("task-done-only", "waiting", "external")).toEqual([
			"agent に渡す(in progress/agent)",
			"自分に引き取る(in progress/user)",
			"保留(pending/user)",
			"完了確認(done/user)",
			"取り消す(archived/user)",
		]);
	});

	it("reads a card dragged on the user's kanban by its column", () => {
		for (const status of ["in progress", "pending"])
			expect(labels("task-done-only", status, "external")).toEqual(
				labels("task-done-only", status, "user"),
			);
		expect(labels("task-done-only", "waiting", "user")).toEqual(
			labels("task-done-only", "waiting", "external"),
		);
		expect(labels("task-ua-open", "waiting", "user", false)).toContain(
			"agent に渡す(backlog/agent)",
		);
		expect(labels("task-done-only", "waiting", "agent")).toEqual([]);
	});

	it("follows tracked on an untracked task", () => {
		expect(labels("task-ua-open", "in progress", "user", false)).toEqual([
			"agent に渡す(backlog/agent)",
			"保留(pending/user)",
			"取り消す(archived/user)",
		]);
	});
});

describe("withReason", () => {
	const cancel = (text: string, reason: string) =>
		withReason(text, CANCEL_REASON_SECTION, reason);
	const note = readFileSync(`${DIR}/task-done-only.md`, "utf8");
	const heads = (text: string) =>
		text.split("\n").filter((l) => l.startsWith("## "));

	it("adds the section before 関連ノート", () => {
		expect(CANCEL_REASON_SECTION).toBe("取り消し理由");
		const got = cancel(note, " 不要になった\n");
		expect(heads(got)).toEqual([
			"## 概要",
			"## 完了条件",
			"## サブタスク",
			"## アクション",
			"## 成果物",
			"## 完了報告",
			"## 取り消し理由",
			"## 関連ノート",
			"## 関連資料",
			"## ログ",
		]);
		expect(got).toContain("## 取り消し理由\n\n不要になった\n\n## 関連ノート");
	});

	it("replaces the body of an existing section", () => {
		const got = cancel(cancel(note, "a"), "b");
		expect(got).toBe(cancel(note, "b"));
	});

	it("replaces a reason with a heading-like line in a code block as a whole", () => {
		const reason = "次の手順:\n\n```sh\n# install\nnpm ci\n```\n\n以上";
		const held = withReason(note, HOLD_REASON_SECTION, reason);
		expect(reasonOf(held, HOLD_REASON_SECTION)).toBe(reason);
		expect(withReason(held, HOLD_REASON_SECTION, "")).toBe(note);
	});

	it("keeps the later sections when the reason has an unclosed code block", () => {
		const held = withReason(note, HOLD_REASON_SECTION, "```\n# x");
		expect(reasonOf(held, HOLD_REASON_SECTION)).toBe("```\n# x");
		expect(withReason(held, HOLD_REASON_SECTION, "")).toBe(note);
	});

	it("appends to a note without the later sections", () => {
		expect(cancel("---\na: 1\n---\n## 概要\n\nx\n", "r")).toBe(
			"---\na: 1\n---\n## 概要\n\nx\n\n## 取り消し理由\n\nr\n",
		);
	});

	it("keeps the hold reason apart from the cancel reason, and removes it when blank", () => {
		const held = withReason(note, HOLD_REASON_SECTION, "返事待ち\n\n- a");
		expect(reasonOf(held, HOLD_REASON_SECTION)).toBe("返事待ち\n\n- a");
		expect(reasonOf(held, CANCEL_REASON_SECTION)).toBe("");
		expect(withReason(held, HOLD_REASON_SECTION, " ")).toBe(note);
		expect(withReason(note, HOLD_REASON_SECTION, "")).toBe(note);
	});
});
