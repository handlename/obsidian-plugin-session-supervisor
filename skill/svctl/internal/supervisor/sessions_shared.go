package supervisor

import (
	"errors"
	"syscall"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const reportToolHead, reportToolTail = "--allowedTools=Bash(hc send ", "sv:*)"

// relatedSections hold the user's context for a task or project: every launch brief carries them.
var relatedSections = []string{"関連ノート", "関連資料"}

func firstWith(items []*Obj, key string, value any) *Obj {
	for _, item := range items {
		if py.Equal(item.V(key), value) {
			return item
		}
	}
	return nil
}

func supervisorDir(statePath string) string { return py.Dir(py.AbsPath(statePath)) }

func readStateV3(path string) (*Obj, error) {
	state, err := readJSON(path)
	if err != nil {
		return nil, err
	}
	if err := requireV3(state, path); err != nil {
		return nil, err
	}
	return state.(*Obj), nil
}

// catching runs f and returns the exception that f raised or panicked with as an error.
func catching(f func() error) (err error) {
	defer func() {
		switch problem := recover().(type) {
		case nil:
		case error:
			err = problem
		default:
			panic(problem)
		}
	}()
	return f()
}

// raiseState carries a StateError through a function that has no error result, up to catchState.
func raiseState(err error) {
	if err != nil {
		panic(err)
	}
}

func catchState(err *error) {
	switch problem := recover().(type) {
	case nil:
	case *StateError:
		*err = problem
	default:
		panic(problem)
	}
}

// exceptionText is f"{type(e).__name__}: {e}".
func exceptionText(err error) string {
	var state *StateError
	var bad *py.JSONError
	var text *py.UnicodeError
	var raised *py.Exception
	switch {
	case errors.As(err, &raised), errors.As(err, &text):
		return err.Error()
	case errors.As(err, &state):
		return "StateError: " + err.Error()
	case errors.As(err, &bad):
		return "JSONDecodeError: " + err.Error()
	case errors.Is(err, ErrTimeout):
		return "TimeoutExpired: " + err.Error()
	}
	name := "OSError"
	var errno syscall.Errno
	if errors.As(err, &errno) {
		switch errno {
		case syscall.ENOENT:
			name = "FileNotFoundError"
		case syscall.EACCES, syscall.EPERM:
			name = "PermissionError"
		case syscall.ENOTDIR:
			name = "NotADirectoryError"
		case syscall.EISDIR:
			name = "IsADirectoryError"
		case syscall.EEXIST:
			name = "FileExistsError"
		case syscall.EPIPE:
			name = "BrokenPipeError"
		case syscall.EAGAIN:
			name = "BlockingIOError"
		}
	}
	return name + ": " + py.OSError(err)
}

// stateValueOrOS reports whether err is one of (StateError, ValueError, OSError). A timeout is none of them.
func stateValueOrOS(err error) bool {
	var raised *py.Exception
	if errors.As(err, &raised) {
		return raised.Type == "ValueError"
	}
	return err != nil && !errors.Is(err, ErrTimeout)
}
