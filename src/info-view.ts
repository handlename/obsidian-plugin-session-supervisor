import { ItemView, type TFile, type WorkspaceLeaf } from "obsidian";
import { noteActions, noteArtifacts } from "./note-info";

export const INFO_VIEW = "session-supervisor-info";

/**
 * The side panel view of the active supervised note: its ID, title, summary, status, and assignee, and for a task its
 * artifacts (`## 成果物`, a row with a URL links to it) and actions (`## アクション`, selecting one jumps to it).
 */
export class InfoView extends ItemView {
	private rendering = 0;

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
		el.empty();
		el.addClass("sv-info-view");
		if (!file || !tags.includes("supervised")) {
			el.createDiv({
				cls: "sv-info-empty",
				text: "supervised タグのあるノートを開いてください",
			});
			return;
		}
		const props = el.createEl("dl", { cls: "sv-info-props" });
		for (const [label, value] of [
			["id", fm.task_id || fm.project_id],
			["title", fm.title || file.basename],
			["summary", fm.summary],
			["status", fm.status],
			["assignee", fm.assignee],
		]) {
			props.createEl("dt", { text: String(label) });
			props.createEl("dd", { text: value == null ? "" : String(value) });
		}
		if (!isTask) return;

		el.createEl("h6", { text: "成果物" });
		const arts = el.createEl("ul", { cls: "sv-info-list" });
		for (const art of noteArtifacts(text)) {
			const li = arts.createEl("li");
			if (art.url)
				li.createEl("a", {
					text: art.text,
					href: art.url,
					cls: "external-link",
					attr: { target: "_blank", rel: "noopener" },
				});
			else li.createSpan({ text: art.text });
			for (const d of art.desc) li.createDiv({ cls: "sv-info-desc", text: d });
		}

		el.createEl("h6", { text: "アクション" });
		const acts = el.createEl("ul", { cls: "sv-info-list" });
		for (const act of noteActions(text)) {
			const label = [act.id && `[${act.id}]`, act.who, act.title]
				.filter(Boolean)
				.join(" ");
			acts
				.createEl("li", { cls: act.done ? "sv-info-done" : "" })
				.createEl("a", { text: label, href: "#" })
				.addEventListener("click", (e) => {
					e.preventDefault();
					void this.jump(file, act.line);
				});
		}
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
