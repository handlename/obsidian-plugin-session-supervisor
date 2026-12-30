// The Go source that svctl is built from, which is also what the plugin carries for a local build.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";

export const SOURCE = "skill/svctl";
// The tests, the build that tests a crash, and the comparison with the Python version are no part of the command;
// neither are hidden files. skill/scripts/setup.sh leaves out the same ones.
const NOT_SHIPPED =
	/((^|\/)\.|^cmd\/|_test\.go$|_guardcrash\.go$|(^|\/)compare_\w+\.go$)/;

/** The paths of the source, relative to SOURCE. */
export const sourcePaths = () =>
	readdirSync(SOURCE, { recursive: true, withFileTypes: true })
		.filter((e) => e.isFile())
		.map((e) =>
			relative(SOURCE, join(e.parentPath, e.name)).split("\\").join("/"),
		)
		.filter((p) => !NOT_SHIPPED.test(p))
		.sort();

/** The version of svctl; setup.sh computes the same. */
export function sourceHash() {
	const digest = createHash("sha256");
	for (const p of sourcePaths())
		digest.update(`${p}\0${readFileSync(join(SOURCE, p), "utf8")}\0`);
	return digest.digest("hex").slice(0, 12);
}
