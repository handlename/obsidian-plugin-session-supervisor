// Command compare answers calls of the ported functions, so that skill/tests/svctl_compare.py can compare them with the
// Python version. It reads one JSON array [function, argument...] per line and writes one JSON value per line. It is a
// test tool and no part of svctl.
package main

import (
	"bufio"
	"fmt"
	"io"
	"os"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/acp"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/guard"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

func str(v any) string { s, _ := v.(string); return s }

func strs(items []string) any {
	out := []any{}
	for _, s := range items {
		out = append(out, s)
	}
	return out
}

func orNil(s string) any {
	if s == "" {
		return nil
	}
	return s
}

var failed = strs([]string{"error"})

var functions = map[string]func(a []any) any{
	"guard_decision": func(a []any) any {
		env, _ := a[2].(*py.Object)
		getenv := func(key string) string { v, _ := env.Get(key); return str(v) }
		message, err := guard.Decide(a[0], str(a[1]), getenv, str(a[3]))
		if err != nil {
			return failed
		}
		return orNil(message)
	},
	"path_violation": func(a []any) any {
		var temp []string
		for _, dir := range a[4].([]any) {
			temp = append(temp, str(dir))
		}
		allowReference, _ := a[5].(bool)
		found, err := guard.PathViolation(str(a[0]), str(a[1]), str(a[2]), str(a[3]), temp, allowReference)
		if err != nil {
			return failed
		}
		return orNil(found)
	},
	"parse_locations": func(a []any) any {
		values, errs := locations.Parse(str(a[0]))
		out := py.NewObject()
		for k, v := range values {
			out.Set(k, v)
		}
		return []any{out, strs(errs)}
	},
	"_strip_ignored": func(a []any) any {
		var lines []string
		for _, l := range a[0].([]any) {
			lines = append(lines, str(l))
		}
		return strs(locations.StripIgnored(lines))
	},
	"_shell_tokens": func(a []any) any {
		tokens, err := py.ShellTokens(str(a[0]))
		if err != nil {
			return failed
		}
		return strs(tokens)
	},
	"_real":        func(a []any) any { return locations.Real(str(a[0])) },
	"_under":       func(a []any) any { return locations.Under(str(a[0]), str(a[1])) },
	"normpath":     func(a []any) any { return py.NormPath(str(a[0])) },
	"quote":        func(a []any) any { return py.Quote(str(a[0])) },
	"repr":         func(a []any) any { return py.Repr(str(a[0])) },
	"splitlines":   func(a []any) any { return strs(py.SplitLines(str(a[0]))) },
	"strip":        func(a []any) any { return py.Strip(str(a[0])) },
	"isdigit":      func(a []any) any { return py.IsDigits(str(a[0])) },
	"with_cwd":     func(a []any) any { return string(acp.WithCwd([]byte(str(a[0])), str(a[1]))) },
	"dumps":        func(a []any) any { return py.Encode(a[0], py.Default) },
	"dumps_utf8":   func(a []any) any { return py.Encode(a[0], py.Format{Item: ", ", Key: ": "}) },
	"dumps_tight":  func(a []any) any { return py.Encode(a[0], py.Format{Item: ",", Key: ":"}) },
	"dumps_state":  func(a []any) any { return py.Encode(a[0], py.Format{Item: ", ", Key: ": ", Indent: 2, Sort: true}) },
	"loads_is_err": func(a []any) any { _, err := py.Decode(str(a[0])); return err != nil },
}

func answer(line string) any {
	value, err := py.Decode(line)
	if err != nil {
		return "compare: " + err.Error()
	}
	call := value.([]any)
	f, ok := functions[str(call[0])]
	if !ok {
		return "compare: unknown function " + str(call[0])
	}
	return f(append(call[1:], nil, nil, nil, nil)) // an argument left out is None
}

func main() {
	in, out := bufio.NewReader(os.Stdin), bufio.NewWriter(os.Stdout)
	for {
		line, err := in.ReadString('\n')
		if err != nil {
			if err != io.EOF {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(1)
			}
			return
		}
		fmt.Fprintln(out, py.Encode(answer(line), py.Default))
		out.Flush()
	}
}
