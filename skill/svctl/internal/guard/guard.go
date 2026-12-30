// Package guard is the PreToolUse hook that keeps the supervisor, the project managers, and sv-chat from changing
// repositories and protected files.
package guard

import (
	"errors"
	"fmt"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// The roles of a guarded session. The supervisor and its subagents have none.
const (
	Manager = "manager"
	Chat    = "chat"
)

var (
	inputKeys = map[string]string{"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path", "Bash": "command"}
	protected = []string{".claude", "state.json", ".supervisor/state_tool.py", ".supervisor/svctl", ".supervisor/core-rules.md", "sv.sh"}
	tails     = map[string]string{
		"":      "The supervisor does not change repositories: send it to a worker session, or read fixed facts with svctl observe.",
		Manager: "The project manager only reads: answer or forward through send_message, or return a plan in your project-report.",
		Chat:    "The chat session changes nothing itself: hand the user's request to sv with svctl chat-send.",
	}
)

// Decide returns the block message for a PreToolUse payload, or "" to allow the call. On an error the payload could not
// be judged.
func Decide(payload any, dir string, getenv func(string) string, role string) (string, error) {
	call, ok := payload.(*py.Object)
	if !ok {
		return "", errors.New("the payload is not an object")
	}
	field := func(o *py.Object, key string) any { v, _ := o.Get(key); return v }
	tool, _ := field(call, "tool_name").(string)
	input, _ := field(call, "tool_input").(*py.Object)
	key, known := inputKeys[tool]
	if !known || input == nil {
		return "", nil
	}
	value, _ := field(input, key).(string)
	if value == "" {
		return "", nil
	}
	var violations []string
	if tool == "Bash" {
		t := Terminals{unchecked: role != ""}
		if role == "" {
			settings, err := locations.Read(dir)
			switch {
			case err == nil:
				t.prefix = settings.NamePrefix()
			case locations.Unusable(err):
				t.unknown = true
			default:
				return "", unreadable(dir, err)
			}
		}
		violations = BashViolations(value, role, t)
	} else {
		cwd, _ := field(call, "cwd").(string)
		if cwd == "" {
			cwd = dir
		}
		config := getenv("CLAUDE_CONFIG_DIR")
		if config == "" {
			config = "~/.claude"
		}
		temp := []string{"/tmp"}
		if v := getenv("TMPDIR"); v != "" {
			temp = append(temp, v)
		}
		found, err := PathViolation(value, cwd, dir, config, temp, role == "")
		if err != nil {
			return "", err
		}
		if found != "" {
			violations = []string{tool + " " + found}
		}
	}
	if len(violations) == 0 {
		return "", nil
	}
	return "[session-supervisor guard] blocked: " + strings.Join(violations, "; ") + ". " + tails[role], nil
}

// PathViolation says why a session may not write path, or returns "".
func PathViolation(path, cwd, dir, config string, temp []string, allowReference bool) (string, error) {
	notes, reference, err := notesOf(dir)
	if err != nil {
		return "", err
	}
	return pathViolation(path, cwd, dir, config, temp, allowReference, notes, reference), nil
}

// notesOf keeps the configured vault protected when only the reference is invalid, and the default one when
// `## Locations` is unusable.
func notesOf(dir string) (notes, reference string, err error) {
	settings, err := locations.Read(dir)
	if err == nil {
		if notes, reference, err = settings.Notes(); err == nil {
			return notes, reference, nil
		}
		if notes, err = settings.Vault(); err == nil {
			return notes, "", nil
		}
	}
	if locations.Unusable(err) {
		return locations.DefaultVault(dir), "", nil
	}
	return "", "", unreadable(dir, err)
}

func unreadable(dir string, err error) error {
	return fmt.Errorf("%w. The user has to repair %s", err, py.Join(dir, "CLAUDE.md"))
}

func pathViolation(path, cwd, dir, config string, temp []string, allowReference bool, notes, reference string) string {
	full := locations.Real(py.Join(locations.Real(cwd), py.ExpandUser(path)))
	under := func(root string) bool { return locations.Under(full, root) }
	switch {
	case under(notes):
		return full + " (vault notes are written only by svctl commit)"
	case under(dir):
		if slices.ContainsFunc(protected, func(rel string) bool { return under(py.Join(dir, rel)) }) {
			return full + " (written only by setup or commit)"
		}
		return ""
	case under(config):
		parts := strings.Split(strings.Trim(strings.TrimPrefix(full, locations.Real(config)), "/"), "/")
		if len(parts) >= 4 && parts[0] == "projects" && parts[2] == "memory" {
			return ""
		}
		return full + " (inside Claude's configuration directory)"
	case slices.ContainsFunc(temp, under):
		return ""
	// Last, so that a reference pointing at a protected file, Claude's configuration or a note stays blocked above.
	case allowReference && reference != "" && full == reference:
		return ""
	}
	return full + " (outside the supervisor directory)"
}
