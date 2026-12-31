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
	return { ok: false, output: output || error.message };
}

/** dir with a leading `~` replaced by home, as a shell would expand it. */
export const expandHome = (dir: string, home: string) =>
	dir === "~" || dir.startsWith("~/") ? home + dir.slice(1) : dir;

const childProcess = () =>
	// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
	require("child_process") as typeof import("child_process");

/**
 * Runs file with args and the PATH of the user's login shell: an Obsidian started from the Dock has a minimal PATH,
 * which would miss go, hc, and herdr-app, and would end up in `worker_path` of CLAUDE.md and in the sessions
 * svctl starts.
 */
async function runWithLoginPath(
	file: string,
	args: string[],
	timeout: number,
	knownPath?: string,
): Promise<SetupResult> {
	const { execFile } = childProcess();
	const shell = process.env.SHELL || "/bin/sh";
	// `env` is a command, not shell syntax, so this works in fish as well as in sh-like shells.
	const path =
		knownPath ??
		(await new Promise<string | undefined>((resolve) =>
			execFile(shell, ["-l", "-c", "env"], { timeout: 10000 }, (_e, out) =>
				resolve(pathFromEnv(String(out ?? ""))),
			),
		));
	const env = { ...process.env, ...(path ? { PATH: path } : {}) };
	return new Promise<SetupResult>((resolve) =>
		execFile(file, args, { env, timeout }, (e, stdout, stderr) =>
			resolve(setupResult(e, String(stdout), String(stderr))),
		),
	).catch((e: Error) => ({ ok: false, output: e.message })); // execFile throws for a program of another platform
}

/**
 * Runs `setup.sh --dir <dir> --vault <vault>`. /bin/bash runs it, because extraction leaves no executable bit. The time
 * covers its download of svctl (at most 4 minutes a try) and a build after it.
 */
export const runSetup = (script: string, dir: string, vault: string) =>
	runWithLoginPath(
		"/bin/bash",
		[script, "--dir", dir, "--vault", vault],
		900000,
	);

export type SvCommand = "start" | "restart" | "stop" | "chat" | "advisor";

/** `- <key>: <value>` of the section `## <heading>` in the supervisor's CLAUDE.md, when it is set. */
function sectionValue(
	claudeMd: string,
	heading: string,
	key: string,
): string | undefined {
	const section = claudeMd
		.split(/^## /m)
		.find((s) => new RegExp(`^${heading}\\s*\\n`).test(s));
	return (
		section?.match(new RegExp(`^- ${key}:(.*)$`, "m"))?.[1]?.trim() || undefined
	);
}

/** `worker_path` of `## Herdr` in the supervisor's CLAUDE.md, when it is set. */
export const workerPath = (claudeMd: string) =>
	sectionValue(claudeMd, "Herdr", "worker_path");

/** The values of `## Locations` the settings tab shows: root ("" for the vault), name_prefix, and advisor. */
export function locations(claudeMd: string): {
	root: string;
	namePrefix: string;
	advisor?: string;
} {
	return {
		root: sectionValue(claudeMd, "Locations", "root") ?? "",
		namePrefix: sectionValue(claudeMd, "Locations", "name_prefix") ?? "",
		advisor: sectionValue(claudeMd, "Locations", "advisor"),
	};
}

/** The text of `<dir>/CLAUDE.md`, or undefined when it cannot be read. */
export function readClaudeMd(dir: string): string | undefined {
	// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
	const { readFileSync } = require("fs") as typeof import("fs");
	// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
	const { homedir } = require("os") as typeof import("os");
	try {
		return readFileSync(`${expandHome(dir, homedir())}/CLAUDE.md`, "utf8");
	} catch {
		return undefined;
	}
}

/** The program that runs a session command of the supervisor directory, and its arguments. */
export const svCommandLine = (dir: string, command: SvCommand) => ({
	tool: `${dir}/.supervisor/svctl`,
	args: ["session", command, "--dir", dir],
});

/**
 * Runs `svctl session <command>` of the supervisor directory. Its PATH is
 * `worker_path` of CLAUDE.md when set, else the login shell's: svctl needs hc and herdr-app, which an interactive shell
 * profile may be the only one to add, and passes this PATH on to the sessions it starts, like workers get worker_path.
 */
export async function runSv(
	dir: string,
	command: SvCommand,
): Promise<SetupResult> {
	// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
	const { statSync } = require("fs") as typeof import("fs");
	// biome-ignore lint/style/useNodejsImportProtocol: esbuild keeps only the bare builtin names external
	const { homedir } = require("os") as typeof import("os");
	const { tool, args } = svCommandLine(expandHome(dir, homedir()), command);
	// An empty file would run as an empty script, which succeeds.
	if (!statSync(tool, { throwIfNoEntry: false })?.size)
		return {
			ok: false,
			output: `${tool} is missing or empty. Run setup first.`,
		};
	// svctl reports a missing CLAUDE.md itself.
	const md = readClaudeMd(dir);
	const path = md === undefined ? undefined : workerPath(md);
	return svResult(
		// ponytail: fixed 10-minute cap; svctl waits about 20 s for each project manager it resumes.
		await runWithLoginPath(tool, args, 600000, path),
	);
}

/** The result of `svctl session`, with a hint when svctl could not run, or could not find hc or herdr-app. */
export function svResult(result: SetupResult): SetupResult {
	if (!result.ok && result.output.startsWith("spawn "))
		return {
			ok: false,
			output: `${result.output}\nsvctl does not run on this machine. Run setup repairs it.`,
		};
	const missing = result.output.match(
		/No such file or directory: '(hc|herdr-app)'/,
	);
	if (result.ok || !missing) return result;
	return {
		ok: false,
		output: `${result.output}\n${missing[1]} was not found on the PATH svctl ran with. Add its directory to worker_path in ## Herdr of the supervisor's CLAUDE.md, or to PATH in your login shell's profile (for example ~/.zprofile).`,
	};
}
