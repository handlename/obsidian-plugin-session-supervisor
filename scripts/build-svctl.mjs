// Builds svctl and writes skill/svctl.json, which names the version that setup expects. Both are written together, so
// that they always agree.
//
// Without SVCTL_RELEASE: build/svctl for this machine, for trying a change without a release.
// With SVCTL_RELEASE=<tag> (the release workflow): build/release/svctl-<os>-<arch>.gz for each platform, whose hashes
// go into skill/svctl.json, so that setup downloads them from the release of that tag.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
	mkdirSync,
	readFileSync,
	renameSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import { resolve } from "node:path";
import { gzipSync } from "node:zlib";
import { SOURCE, sourceHash } from "./svctl-source.mjs";

const PLATFORMS = [
	"darwin-arm64",
	"darwin-amd64",
	"linux-arm64",
	"linux-amd64",
];
const hash = sourceHash();
const release = process.env.SVCTL_RELEASE || null;

function build(platform) {
	const [GOOS, GOARCH] = platform?.split("-") ?? ["", ""];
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
			// Not GOENV: `go env -w` settings of the user must not change the build.
			env: {
				...process.env,
				CGO_ENABLED: "0",
				GOOS,
				GOARCH,
				GOFLAGS: "",
				GOENV: "off",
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
	return built;
}

mkdirSync("build", { recursive: true });
// A local build belongs to no release, even at the commit of one, so there is nothing to download for it.
const assets = {};
if (release) {
	mkdirSync("build/release", { recursive: true });
	for (const platform of PLATFORMS) {
		const file = gzipSync(readFileSync(build(platform)), { level: 9 });
		const name = `svctl-${platform}.gz`;
		assets[name] = createHash("sha256").update(file).digest("hex");
		writeFileSync(`build/release/${name}`, file);
	}
	rmSync("build/.svctl.tmp");
} else {
	// A running svctl keeps its file: replace it, never write into it.
	renameSync(build(), "build/svctl");
}
writeFileSync(
	"skill/svctl.json",
	`${JSON.stringify({ hash, release, assets })}\n`,
);
console.log(
	`build-svctl: ${release ? `build/release for ${release}` : "build/svctl"} ${hash}`,
);
