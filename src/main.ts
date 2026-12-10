import { Plugin } from "obsidian";
import {
	changeStatus,
	markSupervisedViews,
	openNote,
	setTitleAndProject,
} from "./commands";
import { ExternalFileView, FILE_VIEW } from "./file-view";
import { HTML_VIEW, HtmlView } from "./html-view";
import { INFO_VIEW, InfoView } from "./info-view";
import { loadSettings, type SupervisorSettings } from "./settings";
import { SetupSettingTab } from "./setup";
import { extractSkill } from "./skill";

export default class SessionSupervisorPlugin extends Plugin {
	settings!: SupervisorSettings;

	async onload() {
		this.settings = loadSettings(await this.loadData());
		this.addCommand({
			id: "change-status",
			name: "状態を変える",
			callback: () => changeStatus(this.app),
		});
		this.addCommand({
			id: "set-title-and-project",
			name: "タイトルとプロジェクトを設定",
			callback: () => setTitleAndProject(this.app),
		});
		this.addCommand({
			id: "open-note",
			name: "ノートを開く",
			callback: () => openNote(this.app),
		});
		this.addCommand({
			id: "show-note-info",
			name: "ノートの情報をサイドパネルに表示",
			callback: () => this.showInfo(),
		});
		this.registerView(INFO_VIEW, (leaf) => new InfoView(leaf));
		this.addSettingTab(new SetupSettingTab(this.app, this));
		this.registerView(HTML_VIEW, (leaf) => new HtmlView(leaf));
		this.registerView(FILE_VIEW, (leaf) => new ExternalFileView(leaf));
		try {
			this.registerExtensions(["html"], HTML_VIEW);
		} catch (e) {
			// Another plugin already opens .html files; explainer links open with it.
			console.warn("session-supervisor: .html is taken by another plugin", e);
		}
		const mark = () => markSupervisedViews(this.app);
		this.registerEvent(this.app.workspace.on("layout-change", mark));
		this.registerEvent(this.app.workspace.on("file-open", mark));
		this.registerEvent(this.app.metadataCache.on("changed", mark));
		this.app.workspace.onLayoutReady(() => {
			mark();
			extractSkill(this);
		});
	}

	async showInfo() {
		const { workspace } = this.app;
		const leaf =
			workspace.getLeavesOfType(INFO_VIEW)[0] ?? workspace.getRightLeaf(false);
		if (!leaf) return;
		await leaf.setViewState({ type: INFO_VIEW, active: true });
		await workspace.revealLeaf(leaf);
	}
}
