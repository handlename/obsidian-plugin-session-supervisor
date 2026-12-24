import {
	type App,
	getFrontMatterInfo,
	MarkdownView,
	Notice,
	parseYaml,
	type TFile,
} from "obsidian";
import {
	availableMoves,
	CANCEL_REASON_SECTION,
	HOLD_REASON_SECTION,
	noteBody,
	reasonOf,
	withReason,
} from "./moves";
import {
	datedFolder,
	defaultTitle,
	folderRoot,
	parentLink,
	projectTags,
	retag,
	trackedRoots,
	uidPath,
} from "./project";
import { askReason, closeRenamePrompts, noteDialog, pick } from "./ui";

type Frontmatter = Record<string, unknown>;

const tagsOf = (fm: Frontmatter) => ([] as unknown[]).concat(fm.tags ?? []);
const fmOf = (app: App, file: TFile): Frontmatter =>
	app.metadataCache.getFileCache(file)?.frontmatter ?? {};
/** The note the `parent` property of file links to. */
function parentOf(app: App, file: TFile): TFile | null {
	const link = app.metadataCache
		.getFileCache(file)
		?.frontmatterLinks?.find((l) => l.key === "parent")?.link;
	return link ? app.metadataCache.getFirstLinkpathDest(link, file.path) : null;
}

/** The note text including unsaved edits: the open editor's buffer, else the file on disk. */
async function currentText(app: App, file: TFile): Promise<string> {
	const view = app.workspace.getActiveViewOfType(MarkdownView);
	return view?.file === file ? view.editor.getValue() : app.vault.read(file);
}

/** The frontmatter of a note text, null when it has none. */
function frontmatterOf(text: string): Frontmatter | null {
	const info = getFrontMatterInfo(text);
	return info.exists ? (parseYaml(info.frontmatter) ?? {}) : null;
}

const statusOf = (fm: Frontmatter) => `${fm.status ?? ""}/${fm.assignee ?? ""}`;

/** The moves a supervised note with this text offers. */
function movesOf(text: string, fm: Frontmatter | null) {
	if (!fm) return [];
	return availableMoves({
		kind: tagsOf(fm).includes("project") ? "project" : "task",
		tracked: Boolean(fm.task_id || fm.project_id),
		status: String(fm.status ?? ""),
		assignee: String(fm.assignee ?? ""),
		body: noteBody(text),
	});
}

/** The sections that keep the user's reason for a move, by the status it leads to. */
const REASON_SECTIONS: Record<string, string> = {
	archived: CANCEL_REASON_SECTION,
	pending: HOLD_REASON_SECTION,
};

/**
 * Changes status/assignee of the active supervised note to a value notes-scan classifies (state_tool.py user_transition).
 * A move to archived or pending first asks a reason, starting from the one the note has, and writes it into
 * `## 取り消し理由` or `## 保留理由`; a move to waiting asks what the task waits for and writes it into `waiting_for`.
 * Dismissing the dialog changes nothing, and neither does a note that changed under it so that the chosen move no
 * longer applies: the supervisor may have written it in the meantime.
 */
export async function changeStatus(app: App): Promise<void> {
	const file = app.workspace.getActiveFile();
	if (!file || !tagsOf(fmOf(app, file)).includes("supervised")) {
		new Notice("supervised タグのあるノートで実行してください");
		return;
	}
	const text = await currentText(app, file);
	const fm = frontmatterOf(text);
	const now = statusOf(fm ?? {});
	const moves = movesOf(text, fm);
	if (!moves.length) {
		new Notice(`${now} から変えられる操作はありません`);
		return;
	}
	const move = await pick(app, moves, (m) => `${m.label}(${m.to})`);
	if (!move) return;
	const [status, assignee] = move.to.split("/");
	const section = REASON_SECTIONS[status ?? ""];
	const old = section ? reasonOf(text, section) : "";
	const reason = section ? await askReason(app, section, old) : "";
	if (reason === null) return;
	let waitingFor: string | null = null;
	if (status === "waiting") {
		waitingFor = await askReason(
			app,
			move.label,
			String(fm?.waiting_for ?? ""),
			"待っていること",
		);
		if (waitingFor === null) return;
	}
	const stale = () =>
		new Notice(
			"操作中にノートの状態が変わったため、変更しませんでした。もう一度実行してください",
		);
	const latest = await currentText(app, file);
	const latestFm = frontmatterOf(latest);
	if (
		statusOf(latestFm ?? {}) !== now ||
		!movesOf(latest, latestFm).includes(move)
	) {
		stale();
		return;
	}
	if (section && reason.trim() !== old)
		await app.vault.process(file, (t) => withReason(t, section, reason));
	await app.fileManager.processFrontMatter(file, (front: Frontmatter) => {
		if (statusOf(front) !== now) {
			stale();
			return;
		}
		front.status = status;
		front.assignee = assignee;
		if (waitingFor !== null)
			front.waiting_for = waitingFor.trim().replace(/\s+/g, " ") || null;
	});
}

/**
 * Asks the root, the project (or none) of a task note in that root, and the title in one dialog, writes `title` and
 * `parent`, and renames the note to its uid. Choosing another root than the note's (preselected for a note outside
 * every root, for example one a template plugin created at the vault's top) moves it to <root>/YYYY/MM. A project note
 * (tagged `project`) gets no project but its `project_tag`, which replaces the old one in the tags of the tasks linking
 * it; a task gets its project's `project_tag` in its tags and loses the ones of its former project. An empty title
 * keeps the title; dismissing the dialog changes nothing.
 * Obsidian's own "Note title" rename dialog, which Templater opens for a note it creates, is closed first so that the
 * title is asked once.
 */
export async function setTitleAndProject(app: App): Promise<void> {
	const file = app.workspace.getActiveFile();
	if (!file) {
		new Notice("ノートを開いて実行してください");
		return;
	}
	const own = fmOf(app, file);
	if (own.task_id) {
		new Notice("取り込み済みのタスクのプロジェクトは変えられません");
		return;
	}
	closeRenamePrompts();
	const notes = app.vault
		.getMarkdownFiles()
		.filter((f) => f.path !== file.path)
		.map((f) => ({ f, fm: fmOf(app, f) }));
	const roots = trackedRoots(
		notes.map(({ f, fm }) => ({
			folder: f.parent?.path ?? "",
			tracked:
				tagsOf(fm).includes("supervised") &&
				Boolean(fm.task_id || fm.project_id),
		})),
	);
	const here = file.parent?.path ?? "";
	const ownRoot = folderRoot(here);
	const projectsOf = (root: string) =>
		notes
			.filter(
				({ f, fm }) =>
					folderRoot(f.parent?.path ?? "") === root &&
					tagsOf(fm).includes("supervised") &&
					tagsOf(fm).includes("project") &&
					fm.project_id &&
					!["done", "archived"].includes(String(fm.status)),
			)
			.sort((a, b) =>
				String(a.fm.project_id).localeCompare(String(b.fm.project_id)),
			);
	const isProject = tagsOf(own).includes("project");
	const oldTags = projectTags(own.project_tag);
	const form = await noteDialog(app, {
		roots,
		root: roots.includes(ownRoot) ? ownRoot : (roots[0] ?? ownRoot),
		projectsOf: isProject ? undefined : projectsOf,
		projectLabel: ({ f, fm }) => `${fm.project_id} ${fm.title || f.basename}`,
		project:
			projectsOf(ownRoot).find(({ f }) =>
				String(own.parent ?? "").startsWith(
					`[[${f.path.replace(/\.md$/, "")}|`,
				),
			) ?? null,
		title: defaultTitle(own.title, file.basename),
		projectTag: isProject ? oldTags.join(" ") : undefined,
	});
	if (!form) return;
	if (frontmatterOf(await app.vault.read(file))?.task_id) {
		new Notice("操作中にタスクが取り込まれたため、変更しませんでした");
		return;
	}
	const folder =
		form.root === ownRoot ? here : datedFolder(form.root, new Date());
	const moving = folder !== here;
	const choice = form.project;
	const newTitle = form.title.trim();
	const newTags = projectTags(form.projectTag);
	const oldParent = isProject ? null : parentOf(app, file);
	const removed = oldParent
		? projectTags(fmOf(app, oldParent).project_tag)
		: [];
	await app.fileManager.processFrontMatter(file, (front: Frontmatter) => {
		if (isProject) {
			if (newTags.length) front.project_tag = newTags;
			else delete front.project_tag;
		} else {
			const tags = retag(
				front.tags,
				removed,
				choice ? projectTags(choice.fm.project_tag) : [],
			);
			if (tags) front.tags = tags;
		}
		if (choice) {
			front.parent = parentLink(
				choice.f.path,
				String(choice.fm.title || choice.f.basename),
			);
		} else if (!isProject) {
			delete front.parent;
		}
		if (newTitle) front.title = newTitle;
	});
	if (isProject) {
		for (const { f, fm } of notes) {
			if (parentOf(app, f)?.path !== file.path) continue;
			if (!retag(fm.tags, oldTags, newTags)) continue;
			await app.fileManager.processFrontMatter(f, (front: Frontmatter) => {
				front.tags = retag(front.tags, oldTags, newTags) ?? front.tags;
			});
		}
	}
	// Read the uid from the file: the metadata cache may not have caught up with a note just created.
	const uid = frontmatterOf(await app.vault.read(file))?.uid;
	const dest =
		uidPath(folder, file.basename, uid) ??
		(moving ? `${folder}/${file.name}` : null);
	if (!dest) return;
	if (app.vault.getAbstractFileByPath(dest)) {
		new Notice(`${dest} が既にあるので名前と場所を変えません`);
		return;
	}
	if (moving && !app.vault.getFolderByPath(folder))
		await app.vault.createFolder(folder);
	await app.fileManager.renameFile(file, dest);
}

/**
 * Asks a root (the active note's first; not asked when there is one), then opens the tracked project or task note of
 * that root the user picks by its ID, narrowed as they type. Each candidate shows its ID, title, status, and assignee.
 */
export async function openNote(app: App): Promise<void> {
	const notes = app.vault
		.getMarkdownFiles()
		.map((f) => ({ f, fm: fmOf(app, f) }))
		.filter(
			({ fm }) =>
				tagsOf(fm).includes("supervised") && (fm.task_id || fm.project_id),
		)
		.map(({ f, fm }) => ({
			f,
			fm,
			root: folderRoot(f.parent?.path ?? ""),
			id: String(fm.task_id || fm.project_id),
		}));
	const roots = trackedRoots(
		notes.map(({ f }) => ({ folder: f.parent?.path ?? "", tracked: true })),
	);
	if (!roots.length) {
		new Notice("取り込み済みのノートがありません");
		return;
	}
	const active = app.workspace.getActiveFile();
	const here = active ? folderRoot(active.parent?.path ?? "") : null;
	const root =
		roots.length === 1
			? roots[0]
			: await pick(
					app,
					[...roots].sort((a, b) => Number(b === here) - Number(a === here)),
					(r) => r || "(vault)",
				);
	if (root === null) return;
	const note = await pick(
		app,
		notes
			.filter((n) => n.root === root)
			.sort((a, b) => b.id.localeCompare(a.id)),
		({ id, f, fm }) => `${id} ${fm.title || f.basename}`,
		({ fm }) => `${fm.status ?? ""} / ${fm.assignee ?? ""}`,
	);
	if (note) await app.workspace.getLeaf(false).openFile(note.f);
}
