import { ItemView, MarkdownRenderer, type ViewStateResult } from "obsidian";
import { explainerDoc } from "./explainers";

export const FILE_VIEW = "session-supervisor-file";

/**
 * A read-only view of a Markdown or HTML artifact outside the vault, which Obsidian's own views cannot open:
 * Markdown is rendered, HTML is shown in the same sandboxed iframe as the explainer view. Desktop only (reads with fs).
 */
export class ExternalFileView extends ItemView {
	private path = "";

	getViewType(): string {
		return FILE_VIEW;
	}

	getDisplayText(): string {
		return this.path.split(/[\\/]/).pop() || "ファイル";
	}

	getIcon(): string {
		return "file-text";
	}

	getState(): Record<string, unknown> {
		return { path: this.path };
	}

	async setState(state: unknown, result: ViewStateResult): Promise<void> {
		this.path = String((state as { path?: unknown })?.path ?? "");
		await super.setState(state, result);
		await this.render();
	}

	private async render(): Promise<void> {
		const el = this.contentEl;
		el.empty();
		let text: string;
		try {
			// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
			const fs = require("fs") as typeof import("fs");
			text = await fs.promises.readFile(this.path, "utf8");
		} catch (e) {
			el.createDiv({ cls: "sv-info-empty", text: `開けません: ${this.path}` });
			console.warn("session-supervisor: cannot read", this.path, e);
			return;
		}
		if (/\.html$/i.test(this.path)) {
			el.createEl("iframe", {
				cls: "sv-html-view",
				attr: { sandbox: "", srcdoc: explainerDoc(text) },
			});
			return;
		}
		const body = el.createDiv({ cls: "markdown-rendered sv-file-view" });
		await MarkdownRenderer.render(this.app, text, body, "", this);
	}
}
