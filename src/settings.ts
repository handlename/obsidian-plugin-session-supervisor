/**
 * Saved in data.json. state_tool.py attach reads `attachments` (PLUGIN_DATA) before `attachments` of the
 * supervisor's CLAUDE.md, so change both together.
 */
export interface SupervisorSettings {
	/** The vault folder of the figures workers report, by root ("" for the vault root). */
	attachments: Record<string, string>;
}

export const DEFAULT_SETTINGS: SupervisorSettings = { attachments: {} };

/** The settings of data.json, with the entries state_tool.py would refuse left out. */
export function loadSettings(data: unknown): SupervisorSettings {
	const raw = (data as { attachments?: unknown } | null)?.attachments;
	const attachments: Record<string, string> = {};
	if (raw && typeof raw === "object")
		for (const [root, folder] of Object.entries(raw))
			if (typeof folder === "string" && isVaultRelative(folder))
				attachments[root] = folder;
	return { attachments };
}

/** Whether value is a path relative to the vault without "..", as state_tool.py _vault_relative checks. */
export const isVaultRelative = (value: string) =>
	value !== "" &&
	!/^[/~]/.test(value) &&
	value.split("/").every((p) => p !== "" && p !== "." && p !== "..");

/** The settings with the figures folder of root set, or removed when folder is empty. Null when folder is invalid. */
export function setAttachments(
	settings: SupervisorSettings,
	root: string,
	folder: string,
): SupervisorSettings | null {
	const value = folder.trim().replace(/\/+$/, "");
	if (value && !isVaultRelative(value)) return null;
	const { [root]: _, ...rest } = settings.attachments;
	return { attachments: value ? { ...rest, [root]: value } : rest };
}
