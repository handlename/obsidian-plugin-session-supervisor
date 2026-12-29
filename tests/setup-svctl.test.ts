import { spawnSync } from "node:child_process";
import {
	chmodSync,
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	realpathSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, test } from "vitest";

// A checkout with fakes of go, curl, and uname, which note their calls; no test needs Go or the network. Like the real
// one, what the fake go builds prints the version it was given, and notes how its setup is called.
let dir: string;
const at = (path: string) => join(dir, path);
const read = (path: string) => readFileSync(at(path), "utf8");
const log = () => (existsSync(at("log")) ? read("log").trim().split("\n") : []);

function write(path: string, text: string, mode = 0o644) {
	mkdirSync(dirname(at(path)), { recursive: true });
	writeFileSync(at(path), text);
	chmodSync(at(path), mode);
}

const svctl = (hash: string) =>
	`#!/bin/sh\nif [ "$1" = version ]; then echo ${hash}; else echo "svctl $*" >> "${dir}/log"; fi\n`;

function run(command: string, args: string[], env = {}) {
	return spawnSync(command, args, {
		cwd: dir,
		encoding: "utf8",
		env: { PATH: `${at("bin")}:/usr/bin:/bin`, HOME: at("home"), ...env },
	});
}
const node = (script: string, env = {}) => {
	const done = run(process.execPath, [`scripts/${script}`], env);
	expect(done.stderr).toBe("");
};
const setup = (...args: string[]) =>
	run("/bin/bash", ["skill/scripts/setup.sh", "--dir", at("sup"), ...args]);
const expected = () => JSON.parse(read("skill/svctl.json"));

beforeEach(() => {
	dir = realpathSync(mkdtempSync(join(tmpdir(), "setup-svctl-")));
	for (const path of ["scripts", "skill/scripts", "package.json"])
		cpSync(path, at(path), { recursive: true });
	for (const path of ["SKILL.md", "references/a.md", "assets/chat-CLAUDE.md"])
		write(`skill/${path}`, "x\n");
	write("skill/assets/sv.sh", "x\n");
	mkdirSync(at("src"));
	write("skill/svctl/go.mod", "module x\n");
	write("skill/svctl/main.go", "package main // 日本語\n");
	// Their order differs between locales, and only the last ones are no part of the version.
	for (const name of ["a_b.go", "a.go", "aB.go", "B.go", "z/LICENSE"])
		write(`skill/svctl/internal/${name}`, name);
	for (const name of ["a_test.go", ".hidden", "compare_x.go", ".d/x.go"])
		write(`skill/svctl/internal/${name}`, name);
	write("skill/svctl/cmd/main.go", "x");
	write("skill/svctl/x_guardcrash.go", "x");
	write(
		"bin/go",
		`#!/bin/bash
[ "\${GOOS:-}" ] || echo "go $GOPROXY" >> "${dir}/log"
while [ "$1" != -o ]; do case $1 in *sourceHash=*) hash=\${1##*=} ;; esac; shift; done
cat > "$2" <<EOF
${svctl("$hash").replaceAll("$1", "\\$1").replaceAll("$*", "\\$*")}EOF
chmod 755 "$2"
`,
		0o755,
	);
	// Serves the files of the release workflow.
	write(
		"bin/curl",
		`#!/bin/bash
echo "curl \${@: -1}" >> "${dir}/log"
[ ! -e "${dir}/offline" ] || exit 6
while [ "$1" != -o ]; do shift; done
cp "${dir}/build/release/$(basename "$2")" "$2"
`,
		0o755,
	);
	write(
		"bin/uname",
		'#!/bin/sh\n[ "$1" = -s ] && echo Darwin || echo arm64\n',
		0o755,
	);
});
afterEach(() => rmSync(dir, { recursive: true }));

const setupCall = () => `svctl setup --skill ${at("skill")} --dir ${at("sup")}`;
const url =
	"curl https://github.com/handlename/obsidian-plugin-session-supervisor/releases/download/v1.2.3/svctl-darwin-arm64.gz";

test("one build of the plugin embeds the version it built, and its source", () => {
	const build = () => {
		const done = run("npm", ["run", "prebuild"], {
			PATH: `${at("bin")}:${dirname(process.execPath)}:/usr/bin:/bin`,
		});
		expect(done.status, done.stderr).toBe(0);
		return JSON.parse(read("src/skill-files.gen.json")).files;
	};
	const first = build();
	write("skill/svctl/main.go", "package main // changed\n");
	const { files, version } = { files: build(), version: expected().hash };
	expect(JSON.parse(files["svctl.json"])).toEqual(expected());
	expect(read("build/svctl")).toContain(`echo ${version}`);
	expect(files["svctl.json"]).not.toBe(first["svctl.json"]);
	expect(files["svctl/main.go"]).toBe("package main // changed\n");
	expect(Object.keys(files).filter((p) => p.startsWith("svctl/"))).toEqual([
		"svctl/go.mod",
		...["B.go", "a.go", "aB.go", "a_b.go", "z/LICENSE"].map(
			(p) => `svctl/internal/${p}`,
		),
		"svctl/main.go",
	]);
	expect(files["scripts/setup.sh"]).toBe(read("skill/scripts/setup.sh"));
});

describe("with a local build", () => {
	beforeEach(() => {
		node("build-svctl.mjs");
		rmSync(at("log"));
	});

	test("setup takes it, without a download", () => {
		expect(setup("--vault", "/v w").status).toBe(0);
		expect(log()).toEqual([`${setupCall()} --vault /v w`]);
	});

	test("an installed svctl of the expected version is kept", () => {
		rmSync(at("build"), { recursive: true });
		write("sup/.supervisor/svctl", svctl(expected().hash), 0o755);
		expect(setup().status).toBe(0);
		expect(log()).toEqual([setupCall()]);
	});

	test("without it, setup builds the source and never downloads", () => {
		rmSync(at("build"), { recursive: true });
		write("sup/.supervisor/svctl", svctl("000000000000"), 0o755);
		const done = setup();
		expect(done.status, done.stderr).toBe(0);
		expect(log()).toEqual(["go off", setupCall()]);
	});

	test("a source of another version is not built", () => {
		write("skill/svctl/main.go", "package main // changed\n");
		const done = setup("--build");
		expect(done.status).toBe(1);
		expect(done.stderr).toContain(`expects ${expected().hash}`);
		expect(log()).toEqual([]);
	});
});

describe("with a release", () => {
	beforeEach(() => {
		node("build-svctl.mjs", { SVCTL_RELEASE: "v1.2.3" });
	});

	test("it has a file for each platform, and leaves no local build", () => {
		expect(expected().release).toBe("v1.2.3");
		expect(Object.keys(expected().assets)).toEqual(
			["darwin-arm64", "darwin-amd64", "linux-arm64", "linux-amd64"].map(
				(p) => `svctl-${p}.gz`,
			),
		);
		expect(existsSync(at("build/svctl"))).toBe(false);
	});

	test("setup downloads the file of the same tag", () => {
		const done = setup();
		expect(done.status, done.stderr).toBe(0);
		expect(log()).toEqual([url, setupCall()]);
	});

	test("a file with another hash ends setup", () => {
		write("build/release/svctl-darwin-arm64.gz", "other");
		const done = setup();
		expect(done.status).toBe(1);
		expect(done.stderr).toContain("nothing was installed");
		expect(log()).toEqual([url]);
	});

	test("offline, and on other platforms, setup builds the source", () => {
		write("offline", "");
		expect(setup().status).toBe(0);
		write("bin/uname", "#!/bin/sh\necho riscv64\n", 0o755);
		expect(setup().status).toBe(0);
		expect(log()).toEqual([url, "go off", setupCall(), "go off", setupCall()]);
	});

	test("with neither a download nor Go, setup changes nothing", () => {
		write("offline", "");
		rmSync(at("bin/go"));
		write("sup/.supervisor/svctl", svctl("000000000000"), 0o755);
		const done = setup();
		expect(done.status).toBe(1);
		expect(done.stderr).toContain("Nothing was changed");
		expect(log()).toEqual([url]);
		expect(read("sup/.supervisor/svctl")).toBe(svctl("000000000000"));
	});

	test("a build that does not run is not installed", () => {
		write(
			"bin/go",
			'#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\necho x > "$2"\n',
			0o755,
		);
		const done = setup("--build");
		expect(done.status).toBe(1);
		expect(done.stderr).toContain("does not run on this machine");
		expect(log()).toEqual([]);
	});
});

test("setup without --dir prints its usage", () => {
	const done = run("/bin/bash", ["skill/scripts/setup.sh"]);
	expect(done.status).toBe(2);
	expect(done.stderr).toContain("usage: setup.sh --dir");
});
