import { type App, Notice, type TFile } from "obsidian";
import { pick } from "./ui";

interface Templater {
	settings: { templates_folder?: string };
	templater: {
		create_new_note_from_template(template: TFile): Promise<TFile | undefined>;
	};
}

/**
 * Creates a task or project note from the supervisor template of that kind in Templater's template folder (a note
 * tagged `supervised`, and `project` for a project), asking which one when there are several. The note is created as
 * "Templater: Create new note from template" does, so the template's own hook runs set-title-and-project.
 */
export async function createNote(
	app: App,
	kind: "task" | "project",
): Promise<void> {
	const templater = (
		app as unknown as { plugins: { plugins: Record<string, unknown> } }
	).plugins.plugins["templater-obsidian"] as Templater | undefined;
	if (!templater) {
		new Notice("Templater を有効にしてください");
		return;
	}
	const folder = (templater.settings.templates_folder ?? "").replace(
		/^\/+|\/+$/g,
		"",
	);
	const templates = app.vault
		.getMarkdownFiles()
		.filter((f) => !folder || f.path.startsWith(`${folder}/`))
		.filter((f) => {
			const tags = ([] as unknown[]).concat(
				app.metadataCache.getFileCache(f)?.frontmatter?.tags ?? [],
			);
			return (
				tags.includes("supervised") &&
				tags.includes("project") === (kind === "project")
			);
		})
		.sort((a, b) => a.path.localeCompare(b.path));
	const label = kind === "project" ? "プロジェクト" : "タスク";
	if (!templates.length) {
		new Notice(
			`${folder || "vault"} に supervised タグの${label}のテンプレートがありません`,
		);
		return;
	}
	const template =
		templates.length === 1
			? templates[0]
			: await pick(app, templates, (f) => f.path);
	if (!template) return;
	await templater.templater.create_new_note_from_template(template);
}
