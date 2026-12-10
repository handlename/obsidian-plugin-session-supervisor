import type { ExecFileException } from "node:child_process";

export interface SetupResult {
	ok: boolean;
	output: string;
}

/** The PATH line of `env` output, which may follow lines the shell's profile printed. */
export function pathFromEnv(output: string): string | undefined {
	return output
		.split("\n")
		.reverse()
		.find((l) => l.startsWith("PATH="))
		?.slice("PATH=".length);
}

/** The text to show for a finished run of setup: its output, or the error and whatever it printed. */
export function setupResult(
	error: ExecFileException | null,
	stdout: string,
	stderr: string,
): SetupResult {
	const output = [stdout.trim(), stderr.trim()].filter(Boolean).join("\n");
	if (!error) return { ok: true, output };
	if (error.code === "ENOENT")
		return {
			ok: false,
			output:
				"python3 was not found on the PATH of your login shell. Add its directory to PATH in your login shell's profile (for example ~/.zprofile).",
		};
	return { ok: false, output: output || error.message };
}

/**
 * Runs `state_tool.py setup --dir <dir> --vault <vault>` with the PATH of the user's login shell: an Obsidian started
 * from the Dock has a minimal PATH, which would miss python3 and would end up in `worker_path` of CLAUDE.md.
 */
export async function runSetup(
	script: string,
	dir: string,
	vault: string,
): Promise<SetupResult> {
	const { execFile } =
		// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
		require("child_process") as typeof import("child_process");
	const shell = process.env.SHELL || "/bin/sh";
	// `env` is a command, not shell syntax, so this works in fish as well as in sh-like shells.
	const path = await new Promise<string | undefined>((resolve) =>
		execFile(shell, ["-l", "-c", "env"], { timeout: 10000 }, (_e, out) =>
			resolve(pathFromEnv(String(out ?? ""))),
		),
	);
	const env = { ...process.env, ...(path ? { PATH: path } : {}) };
	return new Promise((resolve) =>
		execFile(
			"python3",
			[script, "setup", "--dir", dir, "--vault", vault],
			{ env, timeout: 60000 },
			(e, stdout, stderr) =>
				resolve(setupResult(e, String(stdout), String(stderr))),
		),
	);
}
