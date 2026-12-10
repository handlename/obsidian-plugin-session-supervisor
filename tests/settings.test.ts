import { describe, expect, it } from "vitest";
import { loadSettings, setFolder } from "../src/settings";

describe("settings", () => {
	it("loads only the folders state_tool.py accepts", () => {
		expect(loadSettings(null)).toEqual({
			attachments: {},
			explainers: {},
			supervisorDir: "~/supervisor",
		});
		expect(
			loadSettings({
				attachments: { "": "figs", a: "../x", b: "/abs", c: 1, d: "x/y" },
				explainers: { "": "ex", a: "a//b" },
				supervisorDir: "~/sv",
			}),
		).toEqual({
			attachments: { "": "figs", d: "x/y" },
			explainers: { "": "ex" },
			supervisorDir: "~/sv",
		});
	});

	it("sets, trims, removes, and refuses a folder, keeping the other key", () => {
		const s = {
			attachments: { a: "old" },
			explainers: { a: "ex" },
			supervisorDir: "~/sv",
		};
		expect(setFolder(s, "attachments", "", " figs/sv/ ")).toEqual({
			attachments: { a: "old", "": "figs/sv" },
			explainers: { a: "ex" },
			supervisorDir: "~/sv",
		});
		expect(setFolder(s, "explainers", "a", "")).toEqual({
			attachments: { a: "old" },
			explainers: {},
			supervisorDir: "~/sv",
		});
		expect(setFolder(s, "attachments", "a", "a/../b")).toBeNull();
		expect(setFolder(s, "explainers", "a", "~/x")).toBeNull();
	});
});
