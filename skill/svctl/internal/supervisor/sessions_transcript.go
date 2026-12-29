package supervisor

import (
	"io"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// lastAssistantMessage is {message_ref, text} of the last assistant message with text in a Claude Code transcript (jsonl
// lines), or nil. One message is stored as several entries sharing message.id; their text parts are joined in order.
func lastAssistantMessage(lines []string) *Obj {
	type entry struct {
		id, ref any
		texts   []any
	}
	var entries []entry
	for _, line := range lines {
		value, err := py.Decode(line)
		o, ok := value.(*Obj)
		if err != nil || !ok || o.S("type") != "assistant" || py.Truthy(o.V("isSidechain")) {
			continue
		}
		message := orEmpty(o.V("message"))
		var texts []any
		for _, c := range py.Items(py.Or(message.V("content"), []any{})) {
			if part, ok := c.(*Obj); ok && part.S("type") == "text" && py.Truthy(part.V("text")) {
				texts = append(texts, part.V("text"))
			}
		}
		if texts != nil {
			entries = append(entries, entry{message.V("id"), o.V("uuid"), texts})
		}
	}
	if entries == nil {
		return nil
	}
	last := entries[len(entries)-1]
	parts := last.texts
	if py.Truthy(last.id) {
		parts = nil
		for _, e := range entries {
			if py.Equal(e.id, last.id) {
				parts = append(parts, e.texts...)
			}
		}
	}
	return py.Obj("message_ref", last.ref, "text", strings.Join(py.Strings(parts), "\n"))
}

// transcriptDirName is Claude Code's folder name for a working directory: every character outside [A-Za-z0-9] of the NFD
// form becomes '-'.
func transcriptDirName(cwd string) string {
	return strings.Map(func(r rune) rune {
		if r >= '0' && r <= '9' || r >= 'A' && r <= 'Z' || r >= 'a' && r <= 'z' {
			return r
		}
		return '-'
	}, py.NFD(cwd))
}

// purePath is str(Path(path)): without "." parts and repeated slashes.
func purePath(path string) string {
	parts := slices.DeleteFunc(strings.Split(path, "/"), func(s string) bool { return s == "" || s == "." })
	out := strings.Join(parts, "/")
	switch {
	case strings.HasPrefix(path, "//") && !strings.HasPrefix(path, "///"):
		return "//" + out
	case strings.HasPrefix(path, "/"):
		return "/" + out
	case out == "":
		return "."
	}
	return out
}

// transcriptPath is the transcript of a Claude Code session, looked for under its working directory first.
func transcriptPath(cwd, sessionID string) (string, error) {
	config := os.Getenv("CLAUDE_CONFIG_DIR")
	if config == "" {
		config = py.ExpandUser("~") + "/.claude"
	}
	root := py.Join(purePath(config), "projects")
	direct := py.Join(py.Join(root, transcriptDirName(cwd)), sessionID+".jsonl")
	if py.IsFile(direct) {
		return direct, nil
	}
	dirs, _ := os.ReadDir(root)
	for _, dir := range dirs {
		if path := py.Join(py.Join(root, dir.Name()), sessionID+".jsonl"); py.Exists(path) {
			return path, nil
		}
	}
	return "", fail("no transcript %s.jsonl under %s; read the screen with hc read instead", sessionID, root)
}

// latestRef is message_ref of lastAssistantMessage, read from the end of the transcript when it is there: a transcript
// grows to many megabytes, and every turn reads one per idle session.
func latestRef(path string) (any, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	size, err := f.Seek(0, io.SeekEnd)
	if err != nil {
		return nil, err
	}
	for _, start := range slices.Compact([]int64{max(0, size-1_000_000), 0}) {
		if _, err := f.Seek(start, io.SeekStart); err != nil {
			return nil, err
		}
		data, err := io.ReadAll(f)
		if err != nil {
			return nil, err
		}
		lines := strings.Split(decodeReplacing(data), "\n")
		if start > 0 {
			lines = lines[1:]
		}
		if found := lastAssistantMessage(lines); found != nil {
			return found.V("message_ref"), nil
		}
	}
	return nil, nil
}

// refCache keeps the latest message_ref of each session until its transcript changes.
type refCache struct{ entries map[string]refEntry }

type refEntry struct {
	path     string
	modified time.Time
	size     int64
	ref      any
}

// refReader is _ref_reader: the readRef of turnStart, which gives the message_ref of a session's latest message, or nil.
// cache may be nil; it keeps the answers between readers.
func refReader(state *Obj, cache *refCache) func(handle string) any {
	if cache == nil {
		cache = &refCache{}
	}
	if cache.entries == nil {
		cache.entries = map[string]refEntry{}
	}
	return func(ident string) any {
		_, session, cwd, _, err := herdrTarget(state, ident)
		raiseState(err)
		dir, _ := cwd.(string)
		path, err := transcriptPath(dir, py.Str(session.V("session_id")))
		if err != nil {
			return nil
		}
		info, err := os.Stat(path)
		if err != nil {
			return nil
		}
		known, ok := cache.entries[ident]
		if ok && known.path == path && known.modified.Equal(info.ModTime()) && known.size == info.Size() {
			return known.ref
		}
		ref, err := latestRef(path)
		if err != nil {
			return nil
		}
		cache.entries[ident] = refEntry{path, info.ModTime(), info.Size(), ref}
		return ref
	}
}
