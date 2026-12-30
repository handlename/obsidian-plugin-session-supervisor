// Command svctl carries out the fixed procedures of the session-supervisor skill.
package main

import (
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/acp"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/args"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/guard"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/supervisor"
)

// sourceHash names the source this binary was built from. scripts/build-svctl.mjs sets it.
var sourceHash = "unknown"

// The exit codes of `guard`. Neither is 1 or 2, which the Go runtime and usage errors use. With --hook an allowed call is
// guardAllowed and not 0, because a shell runs an empty svctl as an empty script, which ends with 0.
const (
	guardBlocked = 3
	guardAllowed = 10
)

// beforeGuard is replaced in the build that tests a crash of the guard (tag guardcrash).
var beforeGuard = func() {}

func main() { os.Exit(run(os.Args[1:])) }

func run(argv []string) int {
	if len(argv) == 0 {
		return usage("a command is required")
	}
	switch command, rest := argv[0], argv[1:]; command {
	case "guard":
		return runGuard(rest)
	case "acp":
		return acp.Run(rest, os.Stdin)
	default:
		supervisor.SourceHash = sourceHash
		return supervisor.Main(argv)
	}
}

func usage(problem string) int {
	fmt.Fprintf(os.Stderr, "usage: svctl <command> [options]\nsvctl: error: %s\n", problem)
	return 2
}

func runGuard(argv []string) (code int) {
	values, err := args.ParseOptions(argv, []args.Option{
		{Name: "--dir", Required: true},
		{Name: "--role", Choices: []string{guard.Manager, guard.Chat}},
		{Name: "--hook", Kind: args.Flag},
	})
	if err != nil {
		return usage("guard: " + err.Error())
	}
	// A call that cannot be judged is not let through (ADR 45).
	unjudged := func(problem any) int {
		fmt.Fprintf(os.Stderr, "[session-supervisor guard] blocked: this call could not be checked: %v\n", problem)
		return guardBlocked
	}
	defer func() {
		if problem := recover(); problem != nil {
			code = unjudged(problem)
		}
	}()
	beforeGuard()
	input, err := io.ReadAll(os.Stdin)
	if err != nil {
		return unjudged(err)
	}
	// Bytes that are not UTF-8 must not let a call through. Python replaces them too, except in locales such as en_US.UTF-8.
	payload, err := py.Decode(strings.ToValidUTF8(string(input), "\uFFFD"))
	if err != nil {
		return unjudged(err)
	}
	message, err := guard.Decide(payload, values.S("dir"), os.Getenv, values.S("role"))
	if err != nil {
		return unjudged(err)
	}
	if message != "" {
		fmt.Fprintln(os.Stderr, message)
		return guardBlocked
	}
	if values.Flag("hook") {
		return guardAllowed
	}
	return 0
}
