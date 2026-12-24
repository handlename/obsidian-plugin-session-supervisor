import {
	FileSystemAdapter,
	ItemView,
	Notice,
	Platform,
	setIcon,
	TFile,
	type WorkspaceLeaf,
} from "obsidian";
import { FILE_VIEW } from "./file-view";
import {
	type ActionItem,
	type ArtifactTarget,
	artifactTarget,
	noteActions,
	noteArtifacts,
	opensInObsidian,
} from "./note-info";

export const INFO_VIEW = "session-supervisor-info";

/**
 * The side panel view of the active supervised note: its ID, title, summary, status, and assignee, and for a task what
 * it waits for (`waiting_for`, while its status is waiting), its
 * artifacts (`## 成果物`, a row opens its URL or file) and actions (`## アクション`, selecting one jumps to it).
 */
export class InfoView extends ItemView {
	private rendering = 0;
	/** The note rendered last: rendering it again keeps its scroll position and the fold of its done actions. */
	private shown: TFile | null = null;

	getViewType(): string {
		return INFO_VIEW;
	}

	getDisplayText(): string {
		return "ノートの情報";
	}

	getIcon(): string {
		return "info";
	}

	async onOpen(): Promise<void> {
		const refresh = () => this.refresh();
		this.registerEvent(this.app.workspace.on("file-open", refresh));
		this.registerEvent(
			this.app.metadataCache.on("changed", (file) => {
				if (file === this.app.workspace.getActiveFile()) refresh();
			}),
		);
		await this.refresh();
	}

	private async refresh(): Promise<void> {
		const run = ++this.rendering;
		const file = this.app.workspace.getActiveFile();
		const fm =
			(file && this.app.metadataCache.getFileCache(file)?.frontmatter) || {};
		const tags = ([] as unknown[]).concat(fm.tags ?? []);
		const isTask = !tags.includes("project");
		const text =
			file && isTask && tags.includes("supervised")
				? await this.app.vault.cachedRead(file)
				: "";
		if (run !== this.rendering) return;
		const el = this.contentEl;
		const same = file === this.shown;
		this.shown = file;
		const scroll = same ? el.scrollTop : 0;
		const unfolded = same && !!el.querySelector(".sv-info-done[open]");
		el.empty();
		el.addClass("sv-info-view");
		if (!file || !tags.includes("supervised")) {
			el.createDiv({
				cls: "sv-info-empty",
				text: "supervised タグのあるノートを開いてください",
			});
			return;
		}
		const head = el.createDiv({ cls: "sv-info-head" });
		const id = fm.task_id || fm.project_id;
		if (id) head.createDiv({ cls: "sv-info-id", text: String(id) });
		head.createDiv({
			cls: "sv-info-title",
			text: String(fm.title || file.basename),
		});
		const chips = head.createDiv({ cls: "sv-info-chips" });
		if (fm.status)
			chips.createSpan({
				cls: "sv-info-chip",
				text: String(fm.status),
				attr: { "data-status": String(fm.status) },
			});
		if (fm.assignee)
			chips.createSpan({ cls: "sv-info-who", text: `@${fm.assignee}` });
		if (fm.status === "waiting" && fm.waiting_for)
			head.createDiv({
				cls: "sv-info-waiting",
				text: `待っていること: ${fm.waiting_for}`,
			});
		if (fm.summary)
			head.createEl("p", { cls: "sv-info-summary", text: String(fm.summary) });
		if (!isTask) return;

		const artifacts = noteArtifacts(text);
		const arts = this.section(
			el,
			"成果物",
			artifacts.length,
			!artifacts.length,
		);
		const adapter = this.app.vault.adapter;
		const base =
			adapter instanceof FileSystemAdapter ? adapter.getBasePath() : null;
		for (const art of artifacts) {
			const row = arts.createDiv({ cls: "sv-info-row" });
			const target = artifactTarget(art, base);
			if (target?.kind === "url")
				row.createEl("a", {
					text: art.text,
					href: target.url,
					cls: "external-link",
					attr: { target: "_blank", rel: "noopener" },
				});
			// Outside the vault a file can only be read on desktop (fs); on mobile the row stays plain text.
			else if (target && (target.kind === "vault" || Platform.isDesktopApp)) {
				const a = row.createEl("a", { text: art.text, href: "#" });
				a.addEventListener("click", (e) => {
					e.preventDefault();
					void this.openArtifact(target);
				});
			} else row.createSpan({ text: art.text });
			if (art.badges.length) {
				const badges = row.createDiv({ cls: "sv-info-badges" });
				for (const badge of art.badges)
					badges.createSpan({
						cls: "sv-info-chip sv-info-badge",
						text: badge.text,
						attr: { "data-status": badge.status },
					});
			}
			for (const d of art.desc) row.createDiv({ cls: "sv-info-desc", text: d });
		}

		const actions = noteActions(text);
		const open = actions.filter((a) => !a.done);
		const done = actions.filter((a) => a.done);
		const acts = this.section(el, "アクション", open.length, !actions.length);
		for (const act of open) this.actionRow(acts, file, act);
		if (done.length) {
			const details = acts.createEl("details", { cls: "sv-info-done" });
			details.createEl("summary", { text: `完了 (${done.length})` });
			details.open = unfolded;
			for (const act of done) this.actionRow(details, file, act);
		}
		el.scrollTop = scroll;
	}

	/** A titled section with its item count, saying "なし" when empty. */
	private section(
		el: HTMLElement,
		name: string,
		count: number,
		empty: boolean,
	): HTMLElement {
		const sec = el.createDiv({ cls: "sv-info-section" });
		const h = sec.createDiv({ cls: "sv-info-section-title", text: name });
		h.createSpan({ cls: "sv-info-count", text: String(count) });
		if (empty) sec.createDiv({ cls: "sv-info-none", text: "なし" });
		return sec;
	}

	private actionRow(el: HTMLElement, file: TFile, act: ActionItem): void {
		const row = el.createEl("a", { cls: "sv-info-action", href: "#" });
		const meta = row.createDiv({ cls: "sv-info-action-meta" });
		if (act.done) setIcon(meta.createSpan({ cls: "sv-info-check" }), "check");
		if (act.id) meta.createSpan({ cls: "sv-info-id", text: act.id });
		if (act.who) meta.createSpan({ cls: "sv-info-who", text: act.who });
		row.createDiv({ cls: "sv-info-action-title", text: act.title });
		row.addEventListener("click", (e) => {
			e.preventDefault();
			void this.jump(file, act.line);
		});
	}

	/**
	 * Opens an artifact file: Markdown and HTML inside Obsidian (a vault file in its own view, a file outside the
	 * vault in the read-only file view), any other file with the system's default app.
	 */
	private async openArtifact(target: ArtifactTarget): Promise<void> {
		if (target.kind === "url") return;
		// A vault target exists only with a FileSystemAdapter, an external one only on desktop: both have fs.
		const adapter = this.app.vault.adapter as FileSystemAdapter;
		if (!opensInObsidian(target.path)) {
			const abs =
				target.kind === "vault"
					? adapter.getFullPath(target.path)
					: target.path;
			const { shell } = require("electron") as {
				shell: { openPath(path: string): Promise<string> };
			};
			const err = await shell.openPath(abs);
			if (err) new Notice(`開けません: ${err}`);
			return;
		}
		if (target.kind === "external") {
			await this.app.workspace.getLeaf("tab").setViewState({
				type: FILE_VIEW,
				state: { path: target.path },
				active: true,
			});
			return;
		}
		// Obsidian may shorten the link of a moved page to its name, which only the link resolution finds.
		const file =
			this.app.vault.getAbstractFileByPath(target.path) ??
			this.app.metadataCache.getFirstLinkpathDest(target.path, "");
		if (file instanceof TFile)
			await this.app.workspace.getLeaf("tab").openFile(file);
		else new Notice(`ファイルがありません: ${target.path}`);
	}

	/** Opens file at line, in the tab that already shows it if there is one. */
	private async jump(file: TFile, line: number): Promise<void> {
		const leaf: WorkspaceLeaf =
			this.app.workspace
				.getLeavesOfType("markdown")
				.find((l) => (l.view as { file?: TFile }).file === file) ??
			this.app.workspace.getLeaf(false);
		await leaf.openFile(file, { active: true, eState: { line } });
	}
}
