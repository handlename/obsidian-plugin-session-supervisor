package supervisor

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const chatInbox = ".supervisor/chat"

var chatIDRE = py.Compile(`^C-(\d{4,})$`)

func chatFolder(statePath string) string { return py.Join(supervisorDir(statePath), chatInbox) }

func chatText(a args.Values) (string, error) {
	text := a.S("text")
	if a.S("text-file") != "" {
		var err error
		if text, err = py.ReadText(pathText(a.S("text-file"))); err != nil {
			return "", err
		}
	}
	if py.Strip(text) == "" {
		return "", fail("the text is empty")
	}
	return text, nil
}

func chatPath(statePath, id string) (string, error) {
	if chatIDRE.Match(id) == nil {
		return "", fail("%s is not a chat request id (C-NNNN)", py.Repr(id))
	}
	path := py.Join(chatFolder(statePath), id+".json")
	if !py.Exists(path) {
		return "", fail("no chat request %s", id)
	}
	return path, nil
}

// chatIDs is the ids of the chat requests, oldest first, and the number of the last one.
func chatIDs(folder string) (ids []string, last int) {
	entries, _ := os.ReadDir(folder)
	number := func(id string) int { n, _ := idNumber(chatIDRE, id); return n }
	for _, e := range entries {
		if id, ok := strings.CutSuffix(e.Name(), ".json"); ok && chatIDRE.Match(id) != nil {
			ids, last = append(ids, id), max(last, number(id))
		}
	}
	slices.SortStableFunc(ids, func(a, b string) int { return number(a) - number(b) })
	return ids, last
}

// chatEntries is the chat requests under <dir>/.supervisor/chat, oldest id first.
func chatEntries(statePath string) (entries []*Obj, warnings []string) {
	folder := chatFolder(statePath)
	ids, _ := chatIDs(folder)
	for _, id := range ids {
		value, err := readChat(py.Join(folder, id+".json"))
		if err != nil {
			warnings = append(warnings, id+".json: "+errorText(err))
			continue
		}
		entry, _ := value.(*Obj)
		if _, ok := entry.V("text").(string); !ok || !py.Equal(entry.V("id"), id) {
			warnings = append(warnings, id+".json: not a chat request")
			continue
		}
		entries = append(entries, entry)
	}
	return entries, warnings
}

func readChat(path string) (any, error) {
	text, err := py.ReadText(path)
	if err != nil {
		return nil, err
	}
	return py.Decode(text)
}

// cmdChatSend is for sv-chat: it stores the user's words as a chat request and tells sv. The file, not the signal, is the
// request.
func cmdChatSend(a args.Values) (int, error) {
	text, err := chatText(a)
	if err != nil {
		return 0, err
	}
	notify := a.S("notify")
	if notify == "" {
		prefix, err := dirNamePrefix(supervisorDir(a.S("state")))
		if err != nil {
			return 0, err
		}
		notify = prefix + "sv"
	}
	var context any
	if a.S("context-file") != "" {
		content, err := py.ReadText(pathText(a.S("context-file")))
		if err != nil {
			return 0, err
		}
		context = py.Or(content, nil)
	}
	folder := chatFolder(a.S("state"))
	if err := makeDirs(folder); err != nil {
		return 0, err
	}
	entry := py.Obj("id", "", "at", nowText(), "text", text, "context", context, "reply", nil, "replied_at", nil)
	id := ""
	for _, n := chatIDs(folder); id == ""; {
		n++
		entry.Set("id", fmt.Sprintf("C-%04d", n))
		// Exclusive creation: an id is never reused, even by a second send in the same moment.
		file, err := os.OpenFile(py.Join(folder, entry.S("id")+".json"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o666)
		if errors.Is(err, fs.ErrExist) {
			continue
		} else if err != nil {
			return 0, err
		}
		_, err = file.WriteString(jsonIndent(entry) + "\n")
		if err := errors.Join(err, file.Close()); err != nil {
			return 0, err
		}
		id = entry.S("id")
	}
	done, err := run1("hc", "send", notify, "chat: "+id)
	if err != nil {
		return 0, err
	}
	printJSON(py.Obj("id", id, "notified", done.Code == 0))
	return 0, nil
}

func pendingChat(statePath string) (entries []any, warnings []string, err error) {
	found, warnings := chatEntries(statePath)
	entries = []any{}
	for _, e := range found {
		if e.V("replied_at") == nil {
			entries = append(entries, py.Obj("id", e.V("id"), "at", e.V("at"), "text", e.V("text"), "context", e.V("context")))
		}
	}
	return entries, warnings, nil
}

func cmdChatInbox(a args.Values) (int, error) {
	pending, warnings, err := pendingChat(a.S("state"))
	if err != nil {
		return 0, err
	}
	printJSON(py.Obj("entries", pending, "warnings", py.List(warnings)))
	return 0, nil
}

func cmdChatReply(a args.Values) (int, error) {
	path, err := chatPath(a.S("state"), a.S("id"))
	if err != nil {
		return 0, err
	}
	value, err := readChat(path)
	if err != nil {
		return 0, err
	}
	entry := py.Dict(value)
	if at := entry.V("replied_at"); at != nil {
		return 0, fail("%s was already answered at %s", a.S("id"), py.Str(at))
	}
	text, err := chatText(a)
	if err != nil {
		return 0, err
	}
	entry.Set("reply", text)
	entry.Set("replied_at", nowText())
	if err := writeAtomic(path, jsonIndent(entry)+"\n"); err != nil {
		return 0, err
	}
	fmt.Fprintln(Stdout, py.Encode(py.Obj("id", a.S("id"), "replied_at", entry.V("replied_at")), py.Default))
	return 0, nil
}

func cmdChatWait(a args.Values) (int, error) {
	path, err := chatPath(a.S("state"), a.S("id"))
	if err != nil {
		return 0, err
	}
	for waited := 0.0; ; waited += 2 {
		value, err := readChat(path)
		if err != nil {
			return 0, err
		}
		entry := py.Dict(value)
		if entry.V("replied_at") != nil || waited >= a.Float("timeout") {
			printJSON(py.Obj("id", a.S("id"), "reply", entry.V("reply"), "replied_at", entry.V("replied_at")))
			return 0, nil
		}
		Sleep(2 * time.Second)
	}
}
