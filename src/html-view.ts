import { FileView, type TFile, type WorkspaceLeaf } from "obsidian";
import { explainerDoc } from "./explainers";

export const HTML_VIEW = "session-supervisor-html";

/** Shows a vault .html file (an explainer page) in a sandboxed iframe: no scripts, no external resources. */
export class HtmlView extends FileView {
	private frame: HTMLIFrameElement;

	constructor(leaf: WorkspaceLeaf) {
		super(leaf);
		this.frame = this.contentEl.createEl("iframe", {
			cls: "sv-html-view",
			attr: { sandbox: "" },
		});
	}

	getViewType(): string {
		return HTML_VIEW;
	}

	canAcceptExtension(extension: string): boolean {
		return extension === "html";
	}

	async onLoadFile(file: TFile): Promise<void> {
		this.frame.srcdoc = explainerDoc(await this.app.vault.cachedRead(file));
	}

	async onUnloadFile(): Promise<void> {
		this.frame.srcdoc = "";
	}
}
