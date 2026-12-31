import type { ExecFileException } from "node:child_process";
import {
	chmodSync,
	mkdirSync,
	mkdtempSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
	expandHome,
	locations,
	pathFromEnv,
	runSv,
	setupResult,
	svCommandLine,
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

	it("shows the output, the error output, or the message of the failure", () => {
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
	});

	it("adds a hint when svctl could not find hc or herdr-app", () => {
		const failed = {
			ok: false,
			output: "error: [Errno 2] No such file or directory: 'hc'",
		};
		expect(svResult(failed).output).toMatch(
			/hc was not found on the PATH svctl ran with/,
		);
		const other = {
			ok: false,
			output: "error: personal-sv exists; use restart",
		};
		expect(svResult(other)).toBe(other);
		const done = { ok: true, output: "" };
		expect(svResult(done)).toBe(done);
	});

	it("runs svctl itself, for its own directory", () => {
		expect(svCommandLine("/d", "chat")).toEqual({
			tool: "/d/.supervisor/svctl",
			args: ["session", "chat", "--dir", "/d"],
		});
	});

	it("names the cause and the repair when svctl is missing or cannot run", async () => {
		const dir = mkdtempSync(join(tmpdir(), "run-sv-"));
		const tool = join(dir, ".supervisor/svctl");
		mkdirSync(join(dir, ".supervisor"));
		// worker_path spares the login shell.
		writeFileSync(join(dir, "CLAUDE.md"), "## Herdr\n\n- worker_path: /bin\n");
		const run = async () => await runSv(dir, "stop");
		try {
			expect((await run()).output).toMatch(/is missing or empty. Run setup/);
			writeFileSync(tool, "", { mode: 0o755 });
			expect((await run()).output).toMatch(/is missing or empty. Run setup/);
			writeFileSync(tool, "#!/bin/sh\necho $*\n");
			chmodSync(tool, 0o644);
			const refused = await run();
			expect(refused.ok).toBe(false);
			expect(refused.output).toMatch(/EACCES[\s\S]*Run setup repairs it/);
			chmodSync(tool, 0o755);
			expect(await run()).toEqual({
				ok: true,
				output: `session stop --dir ${dir}`,
			});
		} finally {
			rmSync(dir, { recursive: true });
		}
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
