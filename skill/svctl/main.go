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
)

// sourceHash names the source this binary was built from. scripts/build-svctl.mjs sets it.
var sourceHash = "unknown"

// guardBlocked is the only exit code of `guard` that the hook turns into a block. It is neither 1 nor 2, which the Go
// runtime and usage errors use.
const guardBlocked = 3

// beforeGuard is replaced in the build that tests a crash of the guard (tag guardcrash).
var beforeGuard = func() {}

func main() { os.Exit(run(os.Args[1:])) }

func run(argv []string) int {
	if len(argv) == 0 {
		return usage("a command is required")
	}
	switch command, rest := argv[0], argv[1:]; command {
	case "version":
		if len(rest) > 0 {
			return usage("version takes no arguments")
		}
		fmt.Println(sourceHash)
		return 0
	case "guard":
		return runGuard(rest)
	case "acp":
		return acp.Run(rest, os.Stdin)
	default:
		return usage("unknown command " + py.Repr(command))
	}
}

func usage(problem string) int {
	fmt.Fprintf(os.Stderr, "usage: svctl version|guard|acp ...\nsvctl: error: %s\n", problem)
	return 2
}

func runGuard(argv []string) (code int) {
	values, err := args.Parse(argv, []args.Option{
		{Name: "--dir", Required: true},
		{Name: "--role", Choices: []string{guard.Manager, guard.Chat}},
	})
	if err != nil {
		return usage("guard: " + err.Error())
	}
	// A broken guard must never block the session.
	warn := func(problem any) int {
		fmt.Fprintf(os.Stderr, "[session-supervisor guard] warning: %v\n", problem)
		return 0
	}
	defer func() {
		if problem := recover(); problem != nil {
			code = warn(problem)
		}
	}()
	beforeGuard()
	input, err := io.ReadAll(os.Stdin)
	if err != nil {
		return warn(err)
	}
	// Bytes that are not UTF-8 must not let a call through. Python replaces them too, except in locales such as en_US.UTF-8.
	payload, err := py.Decode(strings.ToValidUTF8(string(input), "\uFFFD"))
	if err != nil {
		return warn(err)
	}
	message, err := guard.Decide(payload, values["dir"], os.Getenv, values["role"])
	if err != nil {
		return warn(err)
	}
	if message != "" {
		fmt.Fprintln(os.Stderr, message)
		return guardBlocked
	}
	return 0
}
