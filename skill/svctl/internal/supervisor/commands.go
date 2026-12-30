package supervisor

import "github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"

// commands are the subcommands with their options; run has what they do.
var commands = map[string][]args.Option{
	"session": {
		{Name: "action", Kind: args.Positional, Required: true, Choices: []string{"start", "restart", "stop", "chat", "advisor"}},
		{Name: "--dir", Required: true},
	},
	"setup": {
		{Name: "--dir", Required: true},
		{Name: "--vault"},
		{Name: "--skill"},
	},
	"restore-hooks": {
		{Name: "--dir", Required: true},
	},
	"version": {},
	"commit": {
		{Name: "--state", Required: true},
		{Name: "--candidate", Required: true},
		{Name: "--notes"},
	},
	"notes-scan": {
		{Name: "--state", Required: true},
	},
	"note-show": {
		{Name: "--state", Required: true},
		{Name: "--uid", Required: true},
		{Name: "--full", Kind: args.Flag},
	},
	"new-note": {
		{Name: "--state", Required: true},
		{Name: "--kind", Required: true, Choices: []string{"task", "project"}},
		{Name: "--count", Kind: args.Number, Default: 1},
	},
	"check-template": {
		{Name: "--kind", Required: true, Choices: []string{"task", "project"}},
		{Name: "--file", Required: true},
	},
	"attach": {
		{Name: "--state", Required: true},
		{Name: "--uid", Required: true},
		{Name: "--worker", Required: true},
		{Name: "--file", Kind: args.Append, Required: true},
	},
	"digest": {
		{Name: "--state", Required: true},
	},
	"parse-report": {
		{Name: "--file", Required: true},
		{Name: "--expect-task"},
		{Name: "--expect-worker"},
		{Name: "--allow-awaiting-manager", Kind: args.Flag},
		{Name: "--state"},
	},
	"parse-project-report": {
		{Name: "--file", Required: true},
		{Name: "--expect-project"},
	},
	"plan-actions": {
		{Name: "--state", Required: true},
		{Name: "--project", Required: true},
		{Name: "--file", Required: true},
		{Name: "--running", Kind: args.Append},
	},
	"roster": {
		{Name: "--state", Required: true},
		{Name: "--project", Required: true},
	},
	"stale-waits": {
		{Name: "--state", Required: true},
		{Name: "--now"},
		{Name: "--hub-minutes", Kind: args.Number, Default: 30},
		{Name: "--review-minutes", Kind: args.Number, Default: 120},
	},
	"manager-reconcile": {
		{Name: "--state", Required: true},
		{Name: "--project", Required: true},
		{Name: "--from"},
		{Name: "--last-message-ref"},
	},
	"vanished-managers": {
		{Name: "--state", Required: true},
		{Name: "--from"},
	},
	"locations": {
		{Name: "--dir", Required: true},
		{Name: "--key", Required: true, Choices: []string{"name_prefix", "herdr_space", "advisor"}},
	},
	"advisor-brief": {
		{Name: "--dir", Required: true},
	},
	"validate-follow-ups": {
		{Name: "--claude-md", Required: true},
	},
	"validate-merge-ready": {
		{Name: "--claude-md", Required: true},
	},
	"pr-status": {
		{Name: "--state", Required: true},
		{Name: "--notes", Required: true},
		{Name: "message", Kind: args.Positional, Required: true},
	},
	"follow-ups": {
		{Name: "--state"},
		{Name: "--candidate", Required: true},
		{Name: "--closed", Kind: args.AppendLists},
		{Name: "--claude-md"},
		{Name: "--task"},
		{Name: "--url"},
		{Name: "--notes"},
	},
	"prepare-dir": {
		{Name: "--claude-md", Required: true},
		{Name: "--show", Kind: args.Flag, Required: true, Group: "mode"},
		{Name: "--work", Required: true, Group: "mode"},
		{Name: "--clone", Required: true, Group: "mode"},
		{Name: "--project", Required: true, Group: "mode"},
	},
	"prepare-worktree": {
		{Name: "--claude-md", Required: true},
		{Name: "--repo", Required: true},
		{Name: "--branch", Required: true},
		{Name: "--base", Required: true},
		{Name: "--slug"},
	},
	"remove-worktree": {
		{Name: "--claude-md", Required: true},
		{Name: "--path", Required: true},
	},
	"launch-plan": {
		{Name: "--state", Required: true},
		{Name: "--claude-md", Required: true},
		{Name: "--worker", Required: true},
		{Name: "--prompt-file"},
		{Name: "--rules", Kind: args.Flag},
		{Name: "--resume", Kind: args.Flag},
		{Name: "--run", Kind: args.Flag},
		{Name: "--exec", Kind: args.Flag},
	},
	"worker-rules": {
		{Name: "--state", Required: true},
		{Name: "--worker", Required: true},
	},
	"worker-runtime": {
		{Name: "--state", Required: true},
		{Name: "--claude-md", Required: true},
		{Name: "--task", Required: true},
		{Name: "--cwd"},
	},
	"send": {
		{Name: "--state", Required: true},
		{Name: "--id", Required: true},
		{Name: "--message-file", Required: true},
	},
	"cloud-send": {
		{Name: "--state", Required: true},
		{Name: "--worker", Required: true},
		{Name: "--message-file", Required: true},
	},
	"last-message": {
		{Name: "--state", Required: true},
		{Name: "--id", Required: true},
		{Name: "--out", Required: true},
	},
	"turn-start": {
		{Name: "--state", Required: true},
		{Name: "--wait", Kind: args.Append},
	},
	"observe": {
		{Name: "--state", Required: true},
		{Name: "--purpose", Required: true, Choices: []string{"kind", "locate", "base", "verify-git", "verify-files", "repo-side", "pr-state", "verify-remote", "git-identity"}},
		{Name: "--id", Required: true},
		{Name: "--target", Kind: args.Append},
	},
	"observe-hc": {
		{Name: "--state", Required: true},
		{Name: "--from"},
	},
	"watch-vault": {
		{Name: "--state", Required: true},
		{Name: "--notify"},
		{Name: "--interval", Kind: args.Float, Default: float64(10)},
		{Name: "--pr-interval", Kind: args.Float, Default: float64(180)},
		{Name: "--grace", Kind: args.Float, Default: float64(300)},
		{Name: "--once", Kind: args.Flag},
	},
	"chat-send": {
		{Name: "--state", Required: true},
		{Name: "--text", Required: true, Group: "text"},
		{Name: "--text-file", Required: true, Group: "text"},
		{Name: "--context-file"},
		{Name: "--notify"},
	},
	"chat-inbox": {
		{Name: "--state", Required: true},
	},
	"chat-reply": {
		{Name: "--state", Required: true},
		{Name: "--id", Required: true},
		{Name: "--text", Required: true, Group: "text"},
		{Name: "--text-file", Required: true, Group: "text"},
	},
	"chat-wait": {
		{Name: "--state", Required: true},
		{Name: "--id", Required: true},
		{Name: "--timeout", Kind: args.Float, Default: float64(120)},
	},
	"serial-check": {
		{Name: "--state", Required: true},
		{Name: "--task", Required: true},
		{Name: "--cwd"},
	},
	"check-cwd": {
		{Name: "--state", Required: true},
		{Name: "--cwd", Required: true},
	},
}

var run map[string]func(args.Values) (int, error)

// Filled here, because some commands name others.
func init() {
	run = map[string]func(args.Values) (int, error){
		"session":              cmdSession,
		"setup":                cmdSetup,
		"restore-hooks":        cmdRestoreHooks,
		"version":              cmdVersion,
		"commit":               cmdCommit,
		"notes-scan":           cmdNotesScan,
		"note-show":            cmdNoteShow,
		"new-note":             cmdNewNote,
		"check-template":       cmdCheckTemplate,
		"attach":               cmdAttach,
		"digest":               cmdDigest,
		"parse-report":         cmdParseReport,
		"parse-project-report": cmdParseProjectReport,
		"plan-actions":         cmdPlanActions,
		"roster":               cmdRoster,
		"stale-waits":          cmdWaits,
		"manager-reconcile":    cmdManagerReconcile,
		"vanished-managers":    cmdVanishedManagers,
		"locations":            cmdLocations,
		"advisor-brief":        cmdAdvisorBrief,
		"validate-follow-ups":  cmdValidateFollowUps,
		"validate-merge-ready": cmdValidateMergeReady,
		"pr-status":            cmdPrStatus,
		"follow-ups":           cmdFollowUps,
		"prepare-dir":          cmdPrepareDir,
		"prepare-worktree":     cmdPrepareWorktree,
		"remove-worktree":      cmdRemoveWorktree,
		"launch-plan":          cmdLaunchPlan,
		"worker-rules":         cmdWorkerRules,
		"worker-runtime":       cmdWorkerRuntime,
		"send":                 cmdSend,
		"cloud-send":           cmdCloudSend,
		"last-message":         cmdLastMessage,
		"turn-start":           cmdTurnStart,
		"observe":              cmdObserve,
		"observe-hc":           cmdObserveHc,
		"watch-vault":          cmdWatchVault,
		"chat-send":            cmdChatSend,
		"chat-inbox":           cmdChatInbox,
		"chat-reply":           cmdChatReply,
		"chat-wait":            cmdChatWait,
		"serial-check":         cmdSerialCheck,
		"check-cwd":            cmdCheckCwd,
	}
}
