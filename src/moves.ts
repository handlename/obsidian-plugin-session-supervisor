import MOVES from "./moves.json";
import { sectionLines } from "./note-info";

export type Kind = "task" | "project";
export type Guard =
	| "confirmable"
	| "not_confirmable"
	| "done_proposed"
	| "not_proposed";

export interface Move {
	kind: Kind;
	label: string;
	from: string[];
	tracked?: boolean;
	when?: Guard;
	to: string;
}

export type Guards = Record<Guard, boolean>;

/** The note text below its frontmatter, as lines (the whole text when it has none). */
export function noteBody(text: string): string[] {
	const lines = text.split("\n");
	const close = lines[0] === "---" ? lines.indexOf("---", 1) : -1;
	return lines.slice(close + 1);
}

/**
 * The `when` guards of the moves, from the note body (state_tool.py's note format).
 * A finished task shows in progress/user with only its completion ask (auto=task_done) open, or done/agent when it
 * belongs to a batch and waits for its batch confirmation task; a project the manager proposes as done shows in
 * progress/user with its completion ask.
 */
export function guards(body: string[], tracked: boolean): Guards {
	// The metadata line sits after one blank line below the heading.
	const meta = (i: number) => body[i + 2] ?? "";
	const open = body.flatMap((line, i) =>
		/^### \[UA-\d+\] @user /.test(line) ? [meta(i)] : [],
	);
	// A numbered subtask left unchecked keeps the task open as well: done/user would cancel it.
	const subtasks = body.some((line) => /^- \[ \] \[ST-\d+\] /.test(line));
	// Without an open completion ask the note does not show that the work is finished, and done/user may cancel it.
	const waiting =
		!subtasks &&
		open.length > 0 &&
		open.every((m) => /^<!-- sv auto=task_done /.test(m));
	const doneProposed =
		tracked &&
		body.some(
			(line) =>
				line.startsWith("### [UA-") &&
				(line.includes("@user プロジェクトの完了を確認してください") ||
					line.includes("@user Confirm that the project is done")),
		);
	return {
		confirmable: tracked && waiting,
		not_confirmable: tracked && !waiting,
		done_proposed: doneProposed,
		// A project the manager has not proposed as done can still be closed by the user (notes-scan row 14).
		not_proposed: tracked && !doneProposed,
	};
}

export interface NoteState {
	kind: Kind;
	tracked: boolean;
	status: string;
	assignee: string;
	body: string[];
}

export function availableMoves(note: NoteState): Move[] {
	const now = `${note.status}/${note.assignee}`;
	const when = guards(note.body, note.tracked);
	return (MOVES as Move[]).filter(
		(m) =>
			m.kind === note.kind &&
			m.from.includes(now) &&
			(m.tracked === undefined || m.tracked === note.tracked) &&
			(m.when === undefined || when[m.when]),
	);
}

export const CANCEL_REASON_SECTION = "取り消し理由";
export const HOLD_REASON_SECTION = "保留理由";

/** The body of the reason section `## <section>` of text, "" when it has none. */
export function reasonOf(text: string, section: string): string {
	return sectionLines(text, section)
		.map(([line]) => line)
		.join("\n")
		.trim();
}

/**
 * text with reason as the body of `## <section>`: an existing one is replaced, or removed when reason is blank; a new
 * one goes where state_tool keeps `## 完了報告`, before `## 関連ノート`, `## 関連資料`, or `## ログ`, else at the end.
 * state_tool keeps sections it does not know as they are.
 */
export function withReason(
	text: string,
	section: string,
	reason: string,
): string {
	const lines = text.split("\n");
	const head = `## ${section}`;
	const block = reason.trim() ? [head, "", reason.trim(), ""] : [];
	const start = lines.indexOf(head);
	if (start >= 0) {
		const end = lines.findIndex((l, i) => i > start && /^#{1,2} /.test(l));
		lines.splice(start, (end < 0 ? lines.length : end) - start, ...block);
		return lines.join("\n");
	}
	if (!block.length) return text;
	const next = lines.findIndex((l) =>
		["## 関連ノート", "## 関連資料", "## ログ"].includes(l),
	);
	if (next < 0) return `${text.replace(/\n*$/, "")}\n\n${block.join("\n")}`;
	lines.splice(next, 0, ...(lines[next - 1]?.trim() ? [""] : []), ...block);
	return lines.join("\n");
}
