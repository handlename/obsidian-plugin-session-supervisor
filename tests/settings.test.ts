import { describe, expect, it } from "vitest";
import { loadSettings, setAttachments } from "../src/settings";

describe("settings", () => {
	it("loads only the folders state_tool.py accepts", () => {
		expect(loadSettings(null)).toEqual({ attachments: {} });
		expect(
			loadSettings({
				attachments: { "": "figs", a: "../x", b: "/abs", c: 1, d: "x/y" },
			}),
		).toEqual({ attachments: { "": "figs", d: "x/y" } });
	});

	it("sets, trims, removes, and refuses a folder", () => {
		const s = { attachments: { a: "old" } };
		expect(setAttachments(s, "", " figs/sv/ ")).toEqual({
			attachments: { a: "old", "": "figs/sv" },
		});
		expect(setAttachments(s, "a", "")).toEqual({ attachments: {} });
		expect(setAttachments(s, "a", "a/../b")).toBeNull();
		expect(setAttachments(s, "a", "~/x")).toBeNull();
	});
});
