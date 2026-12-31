// Package supervisor holds the fixed procedures of the session-supervisor skill: the state and its notes, the sessions,
// and the settings in CLAUDE.md. It works on the JSON values of state.json (py.Object), because it has to report what is
// wrong with a value of any shape, and because it keeps what it does not know.
package supervisor

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"syscall"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// Obj is a JSON object.
type Obj = py.Object

// The world outside, which cmd/compare replaces.
var (
	Stdin  io.Reader = os.Stdin
	Stdout io.Writer = os.Stdout
	Stderr io.Writer = os.Stderr
	Now              = time.Now
	Sleep            = time.Sleep
	Run              = runCommand
	// SkillDir is the folder of the skill that `setup` installs from without --skill; only the tests and cmd/compare set it.
	SkillDir string
	// SourceHash is what `version` prints.
	SourceHash = "unknown"
)

// Command is a program to run. Its output is captured unless Inherit is set.
type Command struct {
	Argv    []string
	Input   *string  // stdin; nil inherits it
	NoInput bool     // stdin is /dev/null
	Dir     string   // "" is the current directory
	Env     []string // nil inherits it
	Timeout time.Duration
	Inherit bool
}

// Result is what subprocess.run returns. Code is negative for a signal, as in Python.
type Result struct {
	Code           int
	Stdout, Stderr string
}

// ErrTimeout is subprocess.TimeoutExpired.
var ErrTimeout = errors.New("the command timed out")

// runCommand fails only when the program could not run to its end.
func runCommand(c Command) (Result, error) {
	ctx := context.Background()
	if c.Timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, c.Timeout)
		defer cancel()
	}
	cmd := exec.CommandContext(ctx, c.Argv[0], c.Argv[1:]...)
	cmd.Dir, cmd.Env, cmd.Stdin = c.Dir, c.Env, os.Stdin
	if c.NoInput {
		cmd.Stdin = nil
	} else if c.Input != nil {
		cmd.Stdin = strings.NewReader(*c.Input)
	}
	if c.Timeout > 0 {
		// A child of the program (the ssh of git) may live on and hold the output open.
		cmd.WaitDelay = time.Second
	}
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	if c.Inherit {
		cmd.Stdout, cmd.Stderr = Stdout, Stderr
		if Stdout == io.Discard {
			cmd.Stdout = nil // /dev/null: a pipe would wait for the children that the program leaves
		}
	}
	err := cmd.Run()
	if ctx.Err() != nil {
		return Result{}, ErrTimeout
	}
	if cmd.ProcessState == nil {
		if errors.Is(err, exec.ErrNotFound) {
			err = &os.PathError{Op: "exec", Path: c.Argv[0], Err: syscall.ENOENT}
		}
		return Result{}, err
	}
	code := cmd.ProcessState.ExitCode()
	if status, ok := cmd.ProcessState.Sys().(syscall.WaitStatus); ok && status.Signaled() {
		code = -int(status.Signal())
	}
	return Result{code, py.Newlines.Replace(out.String()), py.Newlines.Replace(errOut.String())}, nil
}

// run1 runs a command whose output is captured, as subprocess.run(argv, capture_output=True, text=True) does.
func run1(argv ...string) (Result, error) { return Run(Command{Argv: argv}) }

// StateError is a refusal with one or more lines for the caller.
type StateError struct{ Errors []string }

func (e *StateError) Error() string { return strings.Join(e.Errors, "; ") }

func fail(format string, a ...any) error {
	return &StateError{[]string{fmt.Sprintf(format, a...)}}
}

func failLines(lines []string) error { return &StateError{lines} }

// errorText is str(e) of the exception that err stands for.
func errorText(err error) string {
	var state *StateError
	var bad *py.JSONError
	var text *py.UnicodeError
	if errors.As(err, &state) || errors.As(err, &bad) || errors.As(err, &text) || errors.Is(err, ErrTimeout) {
		return err.Error()
	}
	return py.OSError(err)
}

// isOSError reports whether err stands for an OSError: none of our own kinds.
func isOSError(err error) bool {
	var state *StateError
	var bad *py.JSONError
	var text *py.UnicodeError
	return err != nil && !errors.As(err, &state) && !errors.As(err, &bad) && !errors.As(err, &text) && !errors.Is(err, ErrTimeout)
}

// The JSON texts the commands print.
func jsonLine(v any) string { return py.Encode(v, py.Format{Item: ", ", Key: ": "}) }

func printJSON(v any) {
	text := jsonLine(v)
	encodable(text)
	fmt.Fprintln(Stdout, text)
}

// Main runs one command line and returns its exit code. Malformed input ends in an error line, never in a crash.
func Main(argv []string) (code int) {
	command, values, err := args.Parse(argv, commands)
	if err != nil {
		if command == "session" { // the one command that the user types
			fmt.Fprint(Stderr, sessionUsage())
		}
		fmt.Fprintf(Stderr, "svctl: error: %v\n", err)
		return 2
	}
	defer func() {
		problem := recover()
		switch problem := problem.(type) {
		case nil:
			return
		case *py.Exception, runtime.Error:
		case error: // from a function that has no error to return
			code = refuse(problem)
			return
		}
		fmt.Fprintf(Stderr, "error: unexpected %v\n", problem)
		code = 1
	}()
	code, err = run[command](values)
	if err == nil {
		return code
	}
	return refuse(err)
}

// refuse prints why a command stopped and returns its exit code.
func refuse(err error) int {
	var state *StateError
	var text *py.UnicodeError
	switch {
	case errors.As(err, &state):
		for _, line := range state.Errors {
			fmt.Fprintf(Stderr, "error: %s\n", line)
		}
	case errors.As(err, &text):
		fmt.Fprintf(Stderr, "error: unexpected %s\n", errorText(err))
	default:
		fmt.Fprintf(Stderr, "error: %s\n", errorText(err))
	}
	return 1
}
