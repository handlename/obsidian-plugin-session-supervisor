//go:build compare

package supervisor

import (
	"bytes"
	"os"
	"strings"
	"syscall"
	"time"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// Functions answers the calls that skill/tests/svctl_compare.py makes, by the name of the Python function. Each file
// compare_<part>.go adds the functions of its part. An argument left out is nil. The result is a JSON value; compareError
// turns an error into one.
var Functions = map[string]func(a []any) any{"main": compareMain}

func addFunctions(functions map[string]func(a []any) any) {
	for name, f := range functions {
		Functions[name] = f
	}
}

// replay is the callable argument of a call: it answers from the recorded calls of the Python run, in their order. It
// gives nil, false when the arguments differ from the recorded ones.
func replay(v any) func(arguments ...any) (any, bool) {
	record := v.(*Obj).L("calls")
	return func(arguments ...any) (any, bool) {
		if len(record) == 0 {
			return nil, false
		}
		call := record[0].([]any)
		record = record[1:]
		return call[1], py.Equal(call[0], arguments)
	}
}

// replayRun is Run answered by the recorded calls of a runner(argv) argument.
func replayRun(v any) func(Command) (Result, error) {
	next := replay(v)
	return func(c Command) (Result, error) {
		answer, ok := next(py.List(c.Argv))
		result, isResult := answer.(*Obj)
		if !ok || !isResult {
			return Result{}, &StateError{[]string{"not the recorded command: " + strings.Join(c.Argv, " ")}}
		}
		if result.S("error") == "timeout" {
			return Result{}, ErrTimeout
		}
		if result.S("error") == "missing" {
			return Result{}, &os.PathError{Op: "exec", Path: c.Argv[0], Err: syscall.ENOENT}
		}
		code, _ := py.ToInt(result.V("code"))
		return Result{code, result.S("stdout"), result.S("stderr")}, nil
	}
}

// compareError is what the Python side makes of an exception.
func compareError(err error) any {
	if state, ok := err.(*StateError); ok {
		return []any{"StateError", py.List(state.Errors)}
	}
	return []any{"error"}
}

// changedEnv is what an environment changes in that of this process; a removed variable is nil.
func changedEnv(env []string) *Obj {
	out, before, after := py.NewObject(), map[string]string{}, map[string]string{}
	for values, pairs := range map[*map[string]string][]string{&before: os.Environ(), &after: env} {
		for _, pair := range pairs {
			name, value, _ := strings.Cut(pair, "=")
			(*values)[name] = value
		}
	}
	for name := range before {
		if _, kept := after[name]; !kept {
			out.Set(name, nil)
		}
	}
	for name, value := range after {
		if old, had := before[name]; !had || old != value {
			out.Set(name, value)
		}
	}
	return out
}

// compareMain runs a command line at the recorded time and answers every external command from the record of the
// Python run. A command that differs from the recorded one ends the record.
func compareMain(a []any) any {
	request := a[0].(*Obj)
	seconds, _ := request.V("now").(float64)
	now := time.Unix(int64(seconds), int64((seconds-float64(int64(seconds)))*1e9))
	var out, errOut bytes.Buffer
	Stdout, Stderr = &out, &errOut
	Stdin = strings.NewReader(request.S("stdin"))
	SkillDir = request.S("skill")
	Now = func() time.Time { return now }
	Sleep = func(d time.Duration) { now = now.Add(d) }
	calls := []any{}
	tape, recorded := request.V("tape").([]any)
	Run = func(c Command) (Result, error) {
		call := py.Obj("argv", py.List(c.Argv), "input", nil, "cwd", nil)
		if c.Input != nil {
			call.Set("input", *c.Input)
		}
		if c.Dir != "" {
			call.Set("cwd", c.Dir)
		}
		if c.Timeout > 0 {
			call.Set("timeout", c.Timeout.Seconds())
		}
		if c.NoInput {
			call.Set("stdin", "none")
		}
		if c.Env != nil {
			call.Set("env", changedEnv(c.Env))
		}
		calls = append(calls, call)
		if !recorded {
			return runCommand(c)
		}
		if len(tape) == 0 {
			return Result{}, &StateError{[]string{"no recorded command is left for " + strings.Join(c.Argv, " ")}}
		}
		next := tape[0].(*Obj)
		tape = tape[1:]
		if made := next.S("made"); made != "" {
			if err := os.MkdirAll(made, 0o777); err != nil {
				return Result{}, err
			}
		}
		switch next.S("error") {
		case "timeout":
			return Result{}, ErrTimeout
		case "missing":
			return Result{}, &os.PathError{Op: "exec", Path: c.Argv[0], Err: syscall.ENOENT}
		}
		code, _ := py.ToInt(next.V("code"))
		return Result{code, next.S("stdout"), next.S("stderr")}, nil
	}
	var argv []string
	for _, s := range request.L("argv") {
		argv = append(argv, s.(string))
	}
	code := Main(argv)
	return py.Obj("code", code, "stdout", out.String(), "stderr", errOut.String(), "calls", calls)
}
