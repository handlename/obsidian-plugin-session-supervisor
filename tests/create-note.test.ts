import { beforeEach, describe, expect, it, vi } from "vitest";

const notices: string[] = [];
vi.mock("obsidian", () => ({
	Notice: class {
		constructor(m: string) {
			notices.push(m);
		}
	},
}));
const pick = vi.fn();
vi.mock("../src/ui", () => ({ pick: (...a: unknown[]) => pick(...a) }));

const { createNote } = await import("../src/create-note");

const create = vi.fn();
const files: Record<string, string[]> = {
	"_tpl/supervisor/task.md": ["supervised"],
	"_tpl/supervisor/project.md": ["supervised", "project", "task"],
	"_tpl/supervisor/empty.md": [],
	"_tpl/other.md": ["supervised"],
	"notes/T.md": ["supervised"],
};
const fakeApp = (templater: unknown) =>
	({
		plugins: { plugins: { "templater-obsidian": templater } },
		vault: {
			getMarkdownFiles: () => Object.keys(files).map((path) => ({ path })),
		},
		metadataCache: {
			getFileCache: (f: { path: string }) => ({
				frontmatter: { tags: files[f.path] },
			}),
		},
	}) as never;
const templater = (folder: string) => ({
	settings: { templates_folder: folder },
	templater: { create_new_note_from_template: create },
});

beforeEach(() => {
	notices.length = 0;
	create.mockReset();
	pick.mockReset();
});

describe("createNote", () => {
	it("creates a project note from the only project template", async () => {
		await createNote(fakeApp(templater("/_tpl/")), "project");
		expect(pick).not.toHaveBeenCalled();
		expect(create).toHaveBeenCalledWith({ path: "_tpl/supervisor/project.md" });
	});

	it("asks which task template when there are several", async () => {
		pick.mockResolvedValue({ path: "_tpl/supervisor/task.md" });
		await createNote(fakeApp(templater("_tpl")), "task");
		expect(pick.mock.calls[0][1]).toEqual([
			{ path: "_tpl/other.md" },
			{ path: "_tpl/supervisor/task.md" },
		]);
		expect(create).toHaveBeenCalledWith({ path: "_tpl/supervisor/task.md" });
	});

	it("creates nothing when the picker is dismissed", async () => {
		pick.mockResolvedValue(null);
		await createNote(fakeApp(templater("_tpl")), "task");
		expect(create).not.toHaveBeenCalled();
	});

	it("tells when Templater or a template is missing", async () => {
		await createNote(fakeApp(undefined), "task");
		await createNote(fakeApp(templater("_tpl/supervisor/x")), "project");
		expect(create).not.toHaveBeenCalled();
		expect(notices).toEqual([
			"Templater を有効にしてください",
			"_tpl/supervisor/x に supervised タグのプロジェクトのテンプレートがありません",
		]);
	});
});
