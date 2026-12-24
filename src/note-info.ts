// Pure helpers of the info view: the artifacts and actions of a task note's text.

/** One part of a PR's status: its shown label and its sv-art value (`ready` for the merge-ready mark). */
export interface StatusBadge {
	text: string;
	status: string;
}

export interface ArtifactItem {
	text: string;
	/** The status of a `pr` row, taken out of `text`; empty for other rows. */
	badges: StatusBadge[];
	url: string | null;
	/** The absolute path of a `file` row (its sv-art data's `path`), or the vault path of the row's wiki link. */
	path: string | null;
	desc: string[];
}

export interface ActionItem {
	/** `UA-NNNN` / `AA-NNNN`, or "" for an item not numbered yet. */
	id: string;
	who: string;
	title: string;
	/** The 0-based line of the item in the note text (frontmatter included). */
	line: number;
	done: boolean;
}

/** lines with those of fenced code blocks blanked out, by the rule of state_tool's `_strip_ignored`. */
export function withoutFences(lines: string[]): string[] {
	let fence: string | null = null;
	return lines.map((line) => {
		if (fence === null) {
			fence = line.match(/^\s*(`{3,}|~{3,})/)?.[1] ?? null;
			return fence === null ? line : "";
		}
		if (line.trim() === fence) fence = null;
		return "";
	});
}

/**
 * The body of `## <name>` with each line's index: from below the heading up to the next heading of level 1 or 2.
 * Fenced code blocks hold no headings, and their lines are blank.
 */
export function sectionLines(text: string, name: string): [string, number][] {
	const lines = withoutFences(text.split("\n"));
	const start = lines.findIndex((l) => l.trimEnd() === `## ${name}`);
	if (start < 0) return [];
	const rest = lines.map((l, i): [string, number] => [l, i]).slice(start + 1);
	const end = rest.findIndex(([l]) => /^##? /.test(l));
	return end < 0 ? rest : rest.slice(0, end);
}

/** `[[path|label]]`, the link of an `explainer` row. */
const WIKI_LINK_RE = /\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/;
const LINK_RE = /\[((?:\\.|[^\]\\])*)\]\(([^)\s]+)\)/;

/** Kinds of rows that older versions wrote for work branches; they are not artifacts and are not shown. */
const LEGACY_KINDS = ["branch", "commit"];

/**
 * The status text of a pr row (`Open · 承認済み · CI 成功 · マージ可能`) paired with its sv-art `status`.
 * Empty when the two do not match (a row edited by hand), so that the row keeps its text.
 */
function statusBadges(shown: string, status: unknown): StatusBadge[] {
	if (!status || typeof status !== "object") return [];
	const { state, review, ci, ready } = status as Record<string, unknown>;
	const values = [state, review, ci, ...(ready ? ["ready"] : [])];
	const labels = shown.split(" · ").map((l) => l.trim());
	if (labels.length !== values.length || labels.includes("")) return [];
	return labels.map((text, i) => ({ text, status: String(values[i]) }));
}

/** The rows of `## 成果物`: shown text, the url (the sv-art data's, else the row's link), and the child lines. */
export function noteArtifacts(text: string): ArtifactItem[] {
	const items: ArtifactItem[] = [];
	let skipping = false;
	for (const [line] of sectionLines(text, "成果物")) {
		if (!line.trim()) continue;
		const child = line.match(/^\s+(?:[-*] )?(.*)$/);
		if (child) {
			if (!skipping) items.at(-1)?.desc.push((child[1] ?? "").trim());
			continue;
		}
		let data: {
			url?: unknown;
			kind?: unknown;
			path?: unknown;
			status?: unknown;
		} = {};
		const comment = line.match(/<!--\s*sv-art\s+(.*?)\s*-->/);
		if (comment) {
			try {
				data = JSON.parse(comment[1] ?? "");
			} catch {
				// A broken comment still shows the row; its link, if any, comes from the text.
			}
		}
		skipping = LEGACY_KINDS.includes(data.kind as string);
		if (skipping) continue;
		let shown = line
			.replace(/<!--.*?-->/g, "")
			.replace(/\^sv-art-\d+\s*$/, "")
			.replace(/^[-*] /, "")
			.trim();
		if (!shown) continue;
		const wiki = shown.match(WIKI_LINK_RE);
		if (wiki) shown = shown.replace(wiki[0], () => wiki[2] ?? wiki[1] ?? "");
		const link = wiki ? null : shown.match(LINK_RE);
		let badges: StatusBadge[] = [];
		if (link) {
			const end = (link.index ?? 0) + link[0].length;
			badges = statusBadges(shown.slice(end), data.status);
			if (badges.length) shown = shown.slice(0, end);
			shown = shown.replace(LINK_RE, "$1");
		}
		shown = shown.replace(/\\([[\]])/g, "$1").replace(/^`(.*)`$/, "$1");
		const url =
			typeof data.url === "string"
				? data.url
				: wiki
					? null
					: (link?.[2] ?? shown.match(/https?:\/\/\S+/)?.[0] ?? null);
		// Obsidian updates the link, not the data, when the user moves the page: the link comes first.
		// A link to a Markdown file may leave out its extension.
		const linked = wiki?.[1]?.replace(/(^|\/)([^./]+)$/, "$1$2.md");
		const path = linked ?? (typeof data.path === "string" ? data.path : null);
		items.push({ text: shown, badges, url, path, desc: [] });
	}
	return items;
}

export type ArtifactTarget =
	| { kind: "url"; url: string }
	/** A file in the vault, by its vault-relative path. */
	| { kind: "vault"; path: string }
	/** A file outside the vault, by its absolute path. */
	| { kind: "external"; path: string };

/** Where an artifact row leads: its http(s) url, else its file inside or outside the vault at vaultBase (null when unknown). */
export function artifactTarget(
	item: ArtifactItem,
	vaultBase: string | null,
): ArtifactTarget | null {
	if (item.url && /^https?:\/\//i.test(item.url))
		return { kind: "url", url: item.url };
	if (!item.path) return null;
	const slash = (p: string) => p.replace(/\\/g, "/").replace(/\/+$/, "");
	const base = vaultBase && slash(vaultBase);
	const path = slash(item.path);
	if (base && path.startsWith(`${base}/`))
		return { kind: "vault", path: path.slice(base.length + 1) };
	if (!/^(\/|[a-z]:\/)/i.test(path)) return { kind: "vault", path };
	return { kind: "external", path: item.path };
}

/** Whether a file opens inside Obsidian (Markdown, or HTML in the sandboxed view) rather than with the system app. */
export const opensInObsidian = (path: string) => /\.(md|html)$/i.test(path);

/** The items of `## アクション`: open ones (`### ...` headings) and done ones (rows of the `[!done]` callout). */
export function noteActions(text: string): ActionItem[] {
	const items: ActionItem[] = [];
	for (const [line, i] of sectionLines(text, "アクション")) {
		const open = line.match(
			/^### (?:\[((?:UA|AA)-\d+)\] )?(?:(@\S+) )?(.*?)\s*$/,
		);
		const done = line.match(
			/^> - \[((?:UA|AA)-\d+)\] (?:(@\S+) )?(.*?)\s*(?:<!--.*-->)?\s*$/,
		);
		const m = open ?? done;
		if (m)
			items.push({
				id: m[1] ?? "",
				who: m[2] ?? "",
				title: m[3] ?? "",
				line: i,
				done: !open,
			});
	}
	return items;
}
