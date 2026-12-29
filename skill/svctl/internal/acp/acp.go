// Package acp runs an ACP agent (such as claude-agent-acp) whose sessions always work in one directory.
//
// An ACP client sends the working directory of a session as `cwd`, and Agent Client always sends the vault for a new
// chat. Registered as a custom agent there, this command replaces `cwd` in every request, so that a new chat starts in
// <dir>/chat without choosing the directory each time.
package acp

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"strings"
	"syscall"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const usage = "usage: svctl acp <directory> <agent command> [<argument>...]"

// WithCwd returns the JSON-RPC line with params.cwd replaced by cwd, and any other line unchanged.
func WithCwd(line []byte, cwd string) []byte {
	if !bytes.Contains(line, []byte(`"cwd"`)) {
		return line
	}
	value, err := py.Decode(strings.TrimPrefix(string(line), "\uFEFF"))
	if err != nil {
		return line
	}
	message, ok := value.(*py.Object)
	if !ok {
		return line
	}
	if _, ok := message.Get("method"); !ok {
		return line
	}
	value, _ = message.Get("params")
	params, ok := value.(*py.Object)
	if !ok {
		return line
	}
	if _, ok := params.Get("cwd"); !ok {
		return line
	}
	params.Set("cwd", cwd)
	return []byte(py.Encode(message, py.Default) + "\n")
}

func forward(from io.Reader, to io.WriteCloser, cwd string) {
	defer to.Close()
	lines := bufio.NewReader(from)
	for {
		line, err := lines.ReadBytes('\n')
		if len(line) > 0 {
			if _, err := to.Write(WithCwd(line, cwd)); err != nil {
				return // The agent ended; Run returns its exit code.
			}
		}
		if err != nil {
			return
		}
	}
}

// Run runs the agent of argv and returns its exit code, 128 + the signal that ended it.
func Run(argv []string, stdin io.Reader) int {
	if len(argv) < 2 {
		fmt.Fprintln(os.Stderr, usage)
		return 2
	}
	cwd := py.AbsPath(py.ExpandUser(argv[0]))
	if info, err := os.Stat(cwd); err != nil || !info.IsDir() {
		fmt.Fprintf(os.Stderr, "svctl acp: no such directory: %s\n", cwd)
		return 2
	}
	agent := exec.Command(py.ExpandUser(argv[1]), argv[2:]...)
	agent.Dir, agent.Stdout, agent.Stderr = cwd, os.Stdout, os.Stderr
	pipe, err := agent.StdinPipe()
	if err == nil {
		err = agent.Start()
	}
	if err != nil {
		if errors.Is(err, exec.ErrNotFound) || errors.Is(err, fs.ErrNotExist) {
			fmt.Fprintf(os.Stderr, "svctl acp: command not found: %s\n", argv[1])
			return 127
		}
		fmt.Fprintf(os.Stderr, "svctl acp: %v\n", err)
		return 1
	}
	go forward(stdin, pipe, cwd)
	// The forwarding goroutine may still block on stdin; it ends with the process.
	_ = agent.Wait()
	if status, ok := agent.ProcessState.Sys().(syscall.WaitStatus); ok && status.Signaled() {
		return 128 + int(status.Signal())
	}
	return agent.ProcessState.ExitCode()
}
