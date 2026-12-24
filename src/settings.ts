/**
 * Saved in data.json. state_tool.py attach reads `attachments` and `explainers` (PLUGIN_DATA) before `attachments`
 * of the supervisor's CLAUDE.md, so change both together.
 */
export interface SupervisorSettings {
	/** The vault folder of the figures workers report, by root ("" for the vault root). */
	attachments: Record<string, string>;
	/** The vault folder of the explainer pages (.html, .md) workers write, by root. */
	explainers: Record<string, string>;
	/** The supervisor directory that the settings tab runs state_tool.py setup for. */
	supervisorDir: string;
}

export type FolderKey = "attachments" | "explainers";

export const DEFAULT_SETTINGS: SupervisorSettings = {
	attachments: {},
	explainers: {},
	supervisorDir: "~/supervisor",
};

const loadFolders = (raw: unknown) => {
	const folders: Record<string, string> = {};
	if (raw && typeof raw === "object")
		for (const [root, folder] of Object.entries(raw))
			if (typeof folder === "string" && isVaultRelative(folder))
				folders[root] = folder;
	return folders;
};

/** The settings of data.json, with the entries state_tool.py would refuse left out. */
export function loadSettings(data: unknown): SupervisorSettings {
	const d = data as Partial<Record<keyof SupervisorSettings, unknown>> | null;
	return {
		attachments: loadFolders(d?.attachments),
		explainers: loadFolders(d?.explainers),
		supervisorDir:
			typeof d?.supervisorDir === "string" && d.supervisorDir.trim()
				? d.supervisorDir
				: DEFAULT_SETTINGS.supervisorDir,
	};
}

/** Whether value is a path relative to the vault without "..", as state_tool.py _vault_relative checks. */
export const isVaultRelative = (value: string) =>
	value !== "" &&
	!/^[/~]/.test(value) &&
	value.split("/").every((p) => p !== "" && p !== "." && p !== "..");

/** The settings with the folder of key and root set, or removed when folder is empty. Null when folder is invalid. */
export function setFolder(
	settings: SupervisorSettings,
	key: FolderKey,
	root: string,
	folder: string,
): SupervisorSettings | null {
	const value = folder.trim().replace(/\/+$/, "");
	if (value && !isVaultRelative(value)) return null;
	const { [root]: _, ...rest } = settings[key];
	return { ...settings, [key]: value ? { ...rest, [root]: value } : rest };
}

/** The roots to list in the settings tab: those of tracked notes, and those with a folder set. */
export function settingRoots(
	settings: SupervisorSettings,
	tracked: string[],
): string[] {
	const { attachments, explainers } = settings;
	return [
		...new Set([
			...tracked,
			...Object.keys(attachments),
			...Object.keys(explainers),
		]),
	].sort();
}
