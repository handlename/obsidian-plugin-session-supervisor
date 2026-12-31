import {
	type App,
	FileSystemAdapter,
	Notice,
	Platform,
	type Plugin,
	PluginSettingTab,
	Setting,
} from "obsidian";
import { trackedRoots } from "./project";
import {
	locations,
	readClaudeMd,
	runSetup,
	runSv,
	type SvCommand,
} from "./run-setup";
import {
	type FolderKey,
	type SupervisorSettings,
	setFolder,
	settingRoots,
} from "./settings";

/** The roots of the notes the supervisor tracks and of the folders set in this tab. */
function findRoots(app: App, settings: SupervisorSettings): string[] {
	const notes = app.vault.getMarkdownFiles().map((f) => {
		const fm = app.metadataCache.getFileCache(f)?.frontmatter ?? {};
		return {
			folder: f.parent?.path ?? "",
			tracked:
				([] as unknown[]).concat(fm.tags ?? []).includes("supervised") &&
				Boolean(fm.task_id || fm.project_id),
		};
	});
	return settingRoots(settings, trackedRoots(notes));
}

type SettingsHost = Plugin & { settings: SupervisorSettings };

export class SetupSettingTab extends PluginSettingTab {
	constructor(
		app: App,
		private host: SettingsHost,
	) {
		super(app, host);
	}

	display(): void {
		const { containerEl } = this;
		containerEl.empty();
		this.supervisorSetup(containerEl);
		new Setting(containerEl).setName("Roots").setHeading();
		this.showRoots(containerEl);
	}

	/** The supervisor directory (setup.sh with this vault as vault) and its sessions (svctl session); desktop only. */
	private supervisorSetup(el: HTMLElement): void {
		const adapter = this.app.vault.adapter;
		if (!Platform.isDesktopApp || !(adapter instanceof FileSystemAdapter))
			return;
		const skill = `${this.host.manifest.dir}/skill/scripts/setup.sh`;
		const dir = () => this.host.settings.supervisorDir.trim();
		let output: HTMLElement | undefined;
		new Setting(el).setName("Supervisor directory").setHeading();
		new Setting(el)
			.setName("Directory")
			.setDesc(
				"Run setup downloads svctl, the tool of the skill, from the release of this plugin version when it is missing or outdated, places it, CLAUDE.md, and the hooks in this directory, with this vault as vault, and creates the root folder and dashboard of its ## Locations. Run it first, and again after editing ## Locations or updating the plugin: it only adds what is missing, updates a dashboard you have not edited, and keeps your values.",
			)
			.addText((t) =>
				t
					.setPlaceholder("~/supervisor")
					.setValue(this.host.settings.supervisorDir)
					.onChange(async (v) => {
						this.host.settings = { ...this.host.settings, supervisorDir: v };
						refresh();
						await this.host.saveData({
							...((await this.host.loadData()) ?? {}),
							supervisorDir: v,
						});
					}),
			)
			.addButton((b) =>
				b.setButtonText("Run setup").onClick(async () => {
					if (!output) return;
					output.setText("");
					if (!dir()) {
						new Notice("Enter the supervisor directory.");
						return;
					}
					if (!(await adapter.exists(skill))) {
						output.setText(
							`${skill} is missing. Reload the plugin to extract the skill.`,
						);
						return;
					}
					b.setDisabled(true);
					output.removeClass("mod-warning");
					output.setText("Running setup…");
					const result = await runSetup(
						adapter.getFullPath(skill),
						dir(),
						adapter.getBasePath(),
					);
					b.setDisabled(false);
					new Notice(result.ok ? "Setup done." : "Setup failed.");
					output.setText(result.output);
					output.toggleClass("mod-warning", !result.ok);
					refresh();
				}),
			);
		const info = el.createDiv({ cls: "setting-item-description" });

		new Setting(el)
			.setName("Supervisor sessions")
			.setDesc(
				"Start and end the sessions of the directory above in Herdr, with its svctl. The Herdr app must be running.",
			)
			.setHeading();
		const sessions = el.createDiv();
		output = el.createEl("pre", { cls: "sv-setup-output" });

		let busy = false;
		let buttons: { setDisabled(disabled: boolean): unknown }[] = [];
		const refresh = () => {
			const md = dir() ? readClaudeMd(dir()) : undefined;
			const loc = md === undefined ? undefined : locations(md);
			info.setText(
				loc
					? `Root: ${loc.root || "(vault)"} · name_prefix: ${loc.namePrefix || "(none)"}`
					: "No CLAUDE.md in this directory yet: run setup first.",
			);
			const n = (s: string) => `${loc?.namePrefix ?? ""}${s}`;
			const rows: [SvCommand, string, string][] = [
				[
					"start",
					"Start",
					`Start ${n("sv")}, ${n("sv-watch")}, and ${n("sv-chat")}${loc?.advisor ? `, and ${n("sv-advisor")}` : ""}, and resume the project managers. Fails when ${n("sv")} already runs.`,
				],
				[
					"restart",
					"Restart",
					`End ${n("sv")} and ${n("sv-watch")} and start them again; the other sessions keep running. Use it after a plugin update.`,
				],
				[
					"stop",
					"Stop",
					`End ${n("sv")}, ${n("sv-watch")}, ${n("sv-chat")}, and ${n("sv-advisor")}. Workers and project managers keep running.`,
				],
				["chat", "Restart chat", `End ${n("sv-chat")} and start it again.`],
			];
			if (loc?.advisor)
				rows.push([
					"advisor",
					"Restart advisor",
					`End ${n("sv-advisor")} and start it again.`,
				]);
			sessions.empty();
			buttons = [];
			for (const [command, name, desc] of rows)
				new Setting(sessions)
					.setName(name)
					.setDesc(desc)
					.addButton((b) => {
						buttons.push(b);
						b.setButtonText(name)
							.setDisabled(busy)
							.onClick(async () => {
								if (!output) return;
								output.setText("");
								if (!dir()) {
									new Notice("Enter the supervisor directory.");
									return;
								}
								if (
									(command === "restart" || command === "stop") &&
									!window.confirm(
										`svctl session ${command}: end the running sv session?`,
									)
								)
									return;
								// One run at a time: start and stop racing would leave the sessions half started.
								busy = true;
								for (const x of buttons) x.setDisabled(true);
								let result: Awaited<ReturnType<typeof runSv>>;
								try {
									result = await runSv(dir(), command);
								} finally {
									busy = false;
									for (const x of buttons) x.setDisabled(false);
								}
								new Notice(
									result.ok
										? `svctl session ${command} done.`
										: `svctl session ${command} failed.`,
								);
								output.setText(result.output);
								output.toggleClass("mod-warning", !result.ok);
							});
					});
		};
		refresh();
	}

	private showRoots(el: HTMLElement): void {
		const roots = findRoots(this.app, this.host.settings);
		if (!roots.length)
			el.createEl("p", { text: "No tracked notes found in this vault." });
		for (const root of roots) {
			new Setting(el).setName(`Root: ${root || "(vault)"}`).setHeading();
			this.folderSetting(
				el,
				root,
				"attachments",
				"Figures",
				"Vault folder of the figures workers report.",
			);
			this.folderSetting(
				el,
				root,
				"explainers",
				"Explainers",
				"Vault folder of the explainer pages (.html, .md) workers write.",
			);
		}
	}

	private folderSetting(
		el: HTMLElement,
		root: string,
		key: FolderKey,
		name: string,
		desc: string,
	): void {
		new Setting(el)
			.setName(name)
			.setDesc(
				`${desc} Empty to use attachments of CLAUDE.md (default _attachments/supervisor).`,
			)
			.addText((t) =>
				t
					.setPlaceholder("_attachments/supervisor")
					.setValue(this.host.settings[key][root] ?? "")
					.onChange(async (v) => {
						const next = setFolder(this.host.settings, key, root, v);
						t.inputEl.setCustomValidity(
							next ? "" : "Use a folder relative to the vault, without '..'.",
						);
						t.inputEl.reportValidity();
						if (!next) return;
						this.host.settings = next;
						// Keep the keys of data.json this version does not know.
						await this.host.saveData({
							...((await this.host.loadData()) ?? {}),
							...next,
						});
					}),
			);
	}
}
