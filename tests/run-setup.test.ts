import type { ExecFileException } from "node:child_process";
import { describe, expect, it } from "vitest";
import { pathFromEnv, setupResult } from "../src/run-setup";

describe("run-setup", () => {
	it("takes the PATH line of env output after lines a profile printed", () => {
		expect(
			pathFromEnv("Welcome\nPATH=/old\nHOME=/h\nPATH=/a:/b\nSHELL=/bin/zsh\n"),
		).toBe("/a:/b");
		expect(pathFromEnv("HOME=/h\n")).toBeUndefined();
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
});
