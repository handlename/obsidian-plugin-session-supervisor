import type { ExecFileException } from "node:child_process";
import { describe, expect, it } from "vitest";
import {
	expandHome,
	locations,
	pathFromEnv,
	setupResult,
	svResult,
	workerPath,
} from "../src/run-setup";

describe("run-setup", () => {
	it("takes the PATH line of env output after lines a profile printed", () => {
		expect(
			pathFromEnv("Welcome\nPATH=/old\nHOME=/h\nPATH=/a:/b\nSHELL=/bin/zsh\n"),
		).toBe("/a:/b");
		expect(pathFromEnv("HOME=/h\n")).toBeUndefined();
	});

	it("expands a leading ~ to home only", () => {
		expect(expandHome("~/supervisor", "/h")).toBe("/h/supervisor");
		expect(expandHome("~", "/h")).toBe("/h");
		expect(expandHome("/a/~/b", "/h")).toBe("/a/~/b");
		expect(expandHome("~other/x", "/h")).toBe("~other/x");
	});

	it("shows the output, the error output, or a hint when python3 is missing", () => {
		expect(setupResult(null, "created: /d/CLAUDE.md\n", "")).toEqual({
			ok: true,
			output: "created: /d/CLAUDE.md",
		});
		const failed = { code: 1, message: "Command failed" } as ExecFileException;
		expect(setupResult(failed, "", "error: bad\n")).toEqual({
			ok: false,
			output: "error: bad",
		});
		expect(setupResult(failed, "", "")).toEqual({
			ok: false,
			output: "Command failed",
		});
		const missing = { code: "ENOENT", message: "spawn" } as ExecFileException;
		expect(setupResult(missing, "", "").output).toMatch(
			/python3 was not found/,
		);
	});

	it("adds a hint when sv.sh could not find hc or herdr-app", () => {
		const failed = {
			ok: false,
			output: "sv.sh: line 9: hc: command not found",
		};
		expect(svResult(failed).output).toMatch(
			/hc was not found on the PATH sv.sh ran with/,
		);
		const other = {
			ok: false,
			output: "error: personal-sv exists; use restart",
		};
		expect(svResult(other)).toBe(other);
		const done = { ok: true, output: "" };
		expect(svResult(done)).toBe(done);
	});

	it("reads worker_path of ## Herdr only", () => {
		const md =
			"## Locations\n\n- worker_path: /wrong\n\n## Herdr\n\nSettings.\n\n- max_workers: 8\n- worker_path: /a:/b \n\n## Note props\n";
		expect(workerPath(md)).toBe("/a:/b");
		expect(workerPath("## Herdr\n\n- max_workers: 8\n")).toBeUndefined();
		expect(workerPath("## Locations\n- worker_path: /x\n")).toBeUndefined();
	});

	it("reads root, name_prefix, and advisor of ## Locations only", () => {
		const md =
			"## Locations\n\n- vault: ~/v\n- root: supervisor/personal\n- name_prefix: personal-\n- advisor: ~/adv\n\n## Herdr\n\n- root: /wrong\n";
		expect(locations(md)).toEqual({
			root: "supervisor/personal",
			namePrefix: "personal-",
			advisor: "~/adv",
		});
		expect(locations("## Locations\n\n- vault: ~/v\n")).toEqual({
			root: "",
			namePrefix: "",
			advisor: undefined,
		});
	});
});
