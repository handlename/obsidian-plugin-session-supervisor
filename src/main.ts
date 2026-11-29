import { Plugin } from "obsidian";
import {
	changeStatus,
	markSupervisedViews,
	openById,
	setTitleAndProject,
} from "./commands";
import { HTML_VIEW, HtmlView } from "./html-view";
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
			id: "open-by-id",
			name: "ID でノートを開く",
			callback: () => openById(this.app),
		});
		this.addSettingTab(new SetupSettingTab(this.app, this));
		this.registerView(HTML_VIEW, (leaf) => new HtmlView(leaf));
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
}
