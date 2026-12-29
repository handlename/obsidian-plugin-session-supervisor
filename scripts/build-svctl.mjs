// Builds svctl for this machine into build/, for trying a change without a release, and writes skill/svctl.json, which
// names the version that setup expects. Both are written together, so that they always agree.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
	mkdirSync,
	readdirSync,
	readFileSync,
	renameSync,
	writeFileSync,
} from "node:fs";
import { join, relative, resolve } from "node:path";

const SOURCE = "skill/svctl";
// The tests, the build that tests a crash, and the comparison with the Python version are no part of the command;
// neither are hidden files.
const NOT_SHIPPED =
	/((^|\/)\.|^cmd\/|_test\.go$|_guardcrash\.go$|(^|\/)compare_\w+\.go$)/;

const paths = readdirSync(SOURCE, { recursive: true, withFileTypes: true })
	.filter((e) => e.isFile())
	.map((e) =>
		relative(SOURCE, join(e.parentPath, e.name)).split("\\").join("/"),
	)
	.filter((p) => !NOT_SHIPPED.test(p))
	.sort();
const digest = createHash("sha256");
for (const p of paths)
	digest.update(`${p}\0${readFileSync(join(SOURCE, p), "utf8")}\0`);
const hash = digest.digest("hex").slice(0, 12);

mkdirSync("build", { recursive: true });
const built = resolve("build/.svctl.tmp");
const go = spawnSync(
	"go",
	[
		"build",
		"-trimpath",
		"-buildvcs=false",
		"-ldflags",
		`-s -w -X main.sourceHash=${hash}`,
		"-o",
		built,
		".",
	],
	{
		cwd: SOURCE,
		stdio: "inherit",
		env: {
			...process.env,
			CGO_ENABLED: "0",
			GOOS: "",
			GOARCH: "",
			GOFLAGS: "",
		},
	},
);
if (go.error || go.status !== 0) {
	console.error(
		go.error?.code === "ENOENT"
			? "build-svctl: the `go` command is missing. Install Go (https://go.dev/dl/) to build the plugin."
			: `build-svctl: go build failed${go.error ? `: ${go.error.message}` : ""}`,
	);
	process.exit(1);
}
// A running svctl keeps its file: replace it, never write into it.
renameSync(built, "build/svctl");
// A local build belongs to no release, even at the commit of one, so there is nothing to download for it.
writeFileSync(
	"skill/svctl.json",
	`${JSON.stringify({ hash, release: null, assets: {} })}\n`,
);
console.log(`build-svctl: build/svctl ${hash}`);
