import {
	type App,
	FileSystemAdapter,
	Modal,
	Notice,
	normalizePath,
	Platform,
	type Plugin,
	PluginSettingTab,
	Setting,
} from "obsidian";
import {
	dashboardNote,
	defaultDashboard,
	type RootEntry,
	rootEntries,
} from "./dashboard";
import { trackedRoots } from "./project";
import { runSetup, runSv, type SvCommand } from "./run-setup";
import { type FolderKey, type SupervisorSettings, setFolder } from "./settings";

/**
 * Creates the root folder and, when it is missing, the dashboard note of one root. Nothing is saved: the values
 * come from `## Locations` of the supervisor's CLAUDE.md each time.
 */
export async function setupRoot(
	app: App,
	opts: { root: string; templates: string; dashboard: string },
): Promise<"created" | "exists"> {
	const root = opts.root ? normalizePath(opts.root) : "";
	const dashboard = normalizePath(opts.dashboard);
	if (root && !app.vault.getFolderByPath(root))
		await app.vault.createFolder(root);
	if (app.vault.getAbstractFileByPath(dashboard)) return "exists";
	const parent = dashboard.includes("/")
		? dashboard.replace(/\/[^/]+$/, "")
		: "";
	if (parent && !app.vault.getFolderByPath(parent))
		await app.vault.createFolder(parent);
	await app.vault.create(
		dashboard,
		dashboardNote({
			root: root || undefined,
			templates: opts.templates.trim() || undefined,
		}),
	);
	return "created";
}

class SetupModal extends Modal {
	private root = "";
	private templates = "_templates";
	private dashboard = defaultDashboard("");
	private dashboardEdited = false;

	onOpen(): void {
		this.setTitle("Set up a supervisor root");
		const { contentEl } = this;
		contentEl.createEl("p", {
			text: "Enter the values of ## Locations in the supervisor's CLAUDE.md. Run this once per root.",
		});
		let dashboardInput: { setValue(v: string): unknown } | undefined;
		new Setting(contentEl)
			.setName("Root")
			.setDesc("Folder of the notes (root). Empty for the vault root.")
			.addText((t) =>
				t.setPlaceholder("supervisor/work").onChange((v) => {
					this.root = v;
					if (!this.dashboardEdited) {
						this.dashboard = defaultDashboard(v);
						dashboardInput?.setValue(this.dashboard);
					}
				}),
			);
		new Setting(contentEl)
			.setName("Templates")
			.setDesc(
				"Template folder (templates). Its notes are left off the dashboard.",
			)
			.addText((t) =>
				t.setValue(this.templates).onChange((v) => {
					this.templates = v;
				}),
			);
		new Setting(contentEl)
			.setName("Dashboard")
			.setDesc("Dashboard note (dashboard).")
			.addText((t) => {
				dashboardInput = t;
				t.setValue(this.dashboard).onChange((v) => {
					this.dashboard = v;
					this.dashboardEdited = true;
				});
			});
		new Setting(contentEl).addButton((b) =>
			b
				.setButtonText("Set up")
				.setCta()
				.onClick(async () => {
					if (!this.dashboard.trim()) {
						new Notice("Enter the dashboard note.");
						return;
					}
					try {
						const result = await setupRoot(this.app, {
							root: this.root.trim(),
							templates: this.templates,
							dashboard: this.dashboard.trim(),
						});
						new Notice(`${result}: ${normalizePath(this.dashboard.trim())}`);
						this.close();
					} catch (e) {
						new Notice(`Setup failed: ${e}`);
					}
				}),
		);
	}

	onClose(): void {
		this.contentEl.empty();
	}
}

/** The roots of the vault: the dashboard notes it holds and the roots of its tracked notes. */
async function findRoots(app: App): Promise<RootEntry[]> {
	const dashboards: { path: string; text: string }[] = [];
	const notes: { folder: string; tracked: boolean }[] = [];
	for (const f of app.vault.getMarkdownFiles()) {
		const cache = app.metadataCache.getFileCache(f);
		const fm = cache?.frontmatter ?? {};
		notes.push({
			folder: f.parent?.path ?? "",
			tracked:
				([] as unknown[]).concat(fm.tags ?? []).includes("supervised") &&
				Boolean(fm.task_id || fm.project_id),
		});
		if (cache?.sections?.some((s) => s.type === "code"))
			dashboards.push({ path: f.path, text: await app.vault.cachedRead(f) });
	}
	return rootEntries(dashboards, trackedRoots(notes));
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
		new Setting(containerEl)
			.setName("Setup")
			.setDesc(
				"Create a root folder and its dashboard note when it is missing. An existing dashboard is left untouched.",
			)
			.addButton((b) =>
				b
					.setButtonText("Set up")
					.onClick(() => new SetupModal(this.app).open()),
			);
		new Setting(containerEl).setName("Roots").setHeading();
		const list = containerEl.createDiv();
		void this.showRoots(list);
	}

	/** Runs state_tool.py setup of the extracted skill for the supervisor directory, with this vault as its vault. */
	private supervisorSetup(el: HTMLElement): void {
		const adapter = this.app.vault.adapter;
		if (!Platform.isDesktopApp || !(adapter instanceof FileSystemAdapter))
			return;
		const skill = `${this.host.manifest.dir}/skill/scripts/state_tool.py`;
		let output: HTMLElement | undefined;
		new Setting(el)
			.setName("Supervisor directory")
			.setDesc(
				"Run setup of the skill for this directory, with this vault as vault. Run it again after editing ## Locations of its CLAUDE.md: it only adds what is missing and keeps your values.",
			)
			.addText((t) =>
				t
					.setPlaceholder("~/supervisor")
					.setValue(this.host.settings.supervisorDir)
					.onChange(async (v) => {
						this.host.settings = { ...this.host.settings, supervisorDir: v };
						await this.host.saveData({
							...((await this.host.loadData()) ?? {}),
							supervisorDir: v,
						});
					}),
			)
			.addButton((b) =>
				b.setButtonText("Run setup").onClick(async () => {
					const dir = this.host.settings.supervisorDir.trim();
					if (!output) return;
					output.setText("");
					if (!dir) {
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
					const result = await runSetup(
						adapter.getFullPath(skill),
						dir,
						adapter.getBasePath(),
					);
					b.setDisabled(false);
					new Notice(result.ok ? "Setup done." : "Setup failed.");
					output.setText(result.output);
					output.toggleClass("mod-warning", !result.ok);
				}),
			);
		const sv = new Setting(el)
			.setName("Supervisor sessions")
			.setDesc(
				"Run sv.sh of the supervisor directory. start: start sv, sv-watch, and sv-chat. restart: start sv and sv-watch again. stop: end all three. chat: start sv-chat again. Run setup first to place sv.sh.",
			);
		const commands: SvCommand[] = ["start", "restart", "stop", "chat"];
		const buttons: { setDisabled(disabled: boolean): unknown }[] = [];
		for (const command of commands)
			sv.addButton((b) => {
				buttons.push(b);
				b.setButtonText(command).onClick(async () => {
					const dir = this.host.settings.supervisorDir.trim();
					if (!output) return;
					output.setText("");
					if (!dir) {
						new Notice("Enter the supervisor directory.");
						return;
					}
					if (
						(command === "restart" || command === "stop") &&
						!window.confirm(`sv.sh ${command}: end the running sv session?`)
					)
						return;
					// One run at a time: start and stop racing would leave the sessions half started.
					for (const x of buttons) x.setDisabled(true);
					let result: Awaited<ReturnType<typeof runSv>>;
					try {
						result = await runSv(dir, command);
					} finally {
						for (const x of buttons) x.setDisabled(false);
					}
					new Notice(
						result.ok ? `sv.sh ${command} done.` : `sv.sh ${command} failed.`,
					);
					output.setText(result.output);
					output.toggleClass("mod-warning", !result.ok);
				});
			});
		output = el.createEl("pre", { cls: "sv-setup-output" });
	}

	private async showRoots(el: HTMLElement): Promise<void> {
		const roots = await findRoots(this.app);
		if (!roots.length) {
			el.createEl("p", { text: "No roots found in this vault." });
			return;
		}
		const run = async (entries: RootEntry[]) => {
			for (const e of entries) {
				try {
					const result = await setupRoot(this.app, e);
					new Notice(`${result}: ${e.dashboard}`);
				} catch (err) {
					new Notice(`Setup failed for ${e.dashboard}: ${err}`);
				}
			}
			this.display();
		};
		new Setting(el)
			.setName("Re-run setup for all roots")
			.setDesc("Run setup again with the values below.")
			.addButton((b) =>
				b.setButtonText("Re-run all").onClick(() => run(roots)),
			);
		for (const e of roots) {
			const desc = createFragment((f) => {
				f.appendText(`Templates: ${e.templates || "(none)"}`);
				f.createEl("br");
				f.appendText(
					`Dashboard: ${e.dashboard}${e.exists ? "" : " (missing)"}`,
				);
			});
			new Setting(el)
				.setName(`Root: ${e.root || "(vault)"}`)
				.setDesc(desc)
				.addButton((b) => b.setButtonText("Re-run").onClick(() => run([e])));
			this.folderSetting(
				el,
				e.root,
				"attachments",
				"Figures",
				"Vault folder of the figures workers report.",
			);
			this.folderSetting(
				el,
				e.root,
				"explainers",
				"Explainers",
				"Vault folder of the explainer pages (.html) workers write.",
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
