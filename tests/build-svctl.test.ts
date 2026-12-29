import { execFileSync, spawnSync } from "node:child_process";
import {
	chmodSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";

const SCRIPT = resolve("scripts/build-svctl.mjs");
let dir: string;

beforeEach(() => {
	dir = mkdtempSync(join(tmpdir(), "build-svctl-"));
	mkdirSync(join(dir, "skill/svctl/internal"), { recursive: true });
	mkdirSync(join(dir, "bin"));
	write("skill/svctl/go.mod", "module x\n");
	write("skill/svctl/main.go", "package main\n");
	// Stands in for Go, so that `npm test` needs none: writes its arguments to the file after -o.
	write(
		"bin/go",
		'#!/bin/sh\nargs="$*"\nwhile [ "$1" != -o ]; do shift; done\necho "$args" > "$2"\n',
	);
	chmodSync(join(dir, "bin/go"), 0o755);
});
afterEach(() => rmSync(dir, { recursive: true }));

function write(path: string, text: string) {
	writeFileSync(join(dir, path), text);
}

function run(path = `${join(dir, "bin")}:/usr/bin:/bin`) {
	return spawnSync(process.execPath, [SCRIPT], {
		cwd: dir,
		encoding: "utf8",
		env: { PATH: path },
	});
}

function build() {
	const done = run();
	expect(done.stderr).toBe("");
	const expected = JSON.parse(
		readFileSync(join(dir, "skill/svctl.json"), "utf8"),
	);
	return { expected, binary: readFileSync(join(dir, "build/svctl"), "utf8") };
}

test("the binary and the expected version change together", () => {
	const first = build();
	expect(first.binary).toContain(`main.sourceHash=${first.expected.hash}`);
	write("skill/svctl/internal/a.go", "package internal\n");
	const second = build();
	expect(second.expected.hash).not.toBe(first.expected.hash);
	expect(second.binary).toContain(`main.sourceHash=${second.expected.hash}`);
});

test("tests and test-only builds are no part of the version", () => {
	const { hash } = build().expected;
	write("skill/svctl/main_test.go", "package main\n");
	write("skill/svctl/crash_guardcrash.go", "package main\n");
	write("skill/svctl/compare_main.go", "package main\n");
	mkdirSync(join(dir, "skill/svctl/cmd"));
	write("skill/svctl/cmd/main.go", "package main\n");
	expect(build().expected.hash).toBe(hash);
});

test("a local build names no release to download, even at a release tag", () => {
	const git = (...args: string[]) =>
		execFileSync("git", args, { cwd: dir, stdio: "ignore" });
	git("init");
	git("add", ".");
	const id = ["-c", "user.name=t", "-c", "user.email=t@example.com"];
	git(...id, "-c", "commit.gpgsign=false", "commit", "-m", "x");
	git("-c", "tag.gpgsign=false", "tag", "v0.4.0");
	const { hash, ...rest } = build().expected;
	expect(hash).toMatch(/^[0-9a-f]{12}$/);
	expect(rest).toEqual({ release: null, assets: {} });
});

test("a failed build changes nothing", () => {
	const before = build();
	write("skill/svctl/main.go", "package main // changed\n");
	write("bin/go", "#!/bin/sh\nexit 1\n");
	expect(run().status).toBe(1);
	const missing = run("/nonexistent");
	expect(missing.status).toBe(1);
	expect(missing.stderr).toContain("Install Go");
	expect(readFileSync(join(dir, "build/svctl"), "utf8")).toBe(before.binary);
	expect(
		JSON.parse(readFileSync(join(dir, "skill/svctl.json"), "utf8")),
	).toEqual(before.expected);
});
