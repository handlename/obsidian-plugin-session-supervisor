package supervisor

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

var (
	escapeRE    = py.Compile(`\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)`)
	cloudViewRE = py.Compile(`View: (https://claude\.ai/code/(session_[A-Za-z0-9]+))`)
)

// cloudTimeout is how long `claude --cloud` may take to create a session.
const cloudTimeout = 180 * time.Second

// stripEscapes is text without terminal escapes: CSI sequences and OSC ones such as hyperlinks.
func stripEscapes(text string) string {
	return escapeRE.Sub(text, func(*py.M) string { return "" })
}

// parseCloudCreated is {session_id, url} from what `claude --cloud` printed (terminal escapes included), or nil.
func parseCloudCreated(output string) *Obj {
	m := cloudViewRE.Search(stripEscapes(output))
	if m == nil {
		return nil
	}
	return py.Obj("session_id", m.Group(2), "url", m.Group(1))
}

// runInPTY is the exit status and output of argv run on a pseudo-terminal: `claude --cloud` refuses to create a session
// without one.
func runInPTY(argv []string, cwd string, timeout time.Duration) (int, string, error) {
	master, slave, err := openPTY()
	if err != nil {
		return 0, "", err
	}
	defer master.Close()
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Dir, cmd.Stdin, cmd.Stdout, cmd.Stderr = cwd, slave, slave, slave
	cmd.Env = os.Environ() // without it, exec sets PWD
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true, Setctty: true}
	err = startIn(cmd, cwd)
	slave.Close()
	if err != nil {
		// As the terminal shows what the child of a fork says.
		return 127, fmt.Sprintf("cannot run %s in %s: %s\r\n", argv[0], cwd, py.OSError(err)), nil
	}
	chunks := make(chan []byte)
	stop := make(chan struct{})
	defer close(stop)
	go func() {
		defer close(chunks)
		for {
			buffer := make([]byte, 4096)
			n, err := master.Read(buffer) // EIO on Linux once the child closed the terminal
			if n > 0 {
				select {
				case chunks <- buffer[:n]:
				case <-stop:
					return
				}
			}
			if err != nil {
				return
			}
		}
	}()
	var output []byte
	deadline := time.After(timeout)
	for open := true; open; {
		select {
		case chunk, more := <-chunks:
			output, open = append(output, chunk...), more
		case <-deadline:
			open = false
		}
	}
	// What the kernel does when the master closes, which has to wait here until the last read ends.
	syscall.Kill(-cmd.Process.Pid, syscall.SIGHUP)
	return waitOrTerminate(cmd.Process.Pid), decodeReplacing(output), nil
}

// startIn starts cmd with the errors of chdir and execvp.
func startIn(cmd *exec.Cmd, cwd string) error {
	info, err := os.Stat(cwd)
	if err != nil {
		return &os.PathError{Op: "chdir", Path: cwd, Err: errors.Unwrap(err)}
	}
	if !info.IsDir() {
		return &os.PathError{Op: "chdir", Path: cwd, Err: syscall.ENOTDIR}
	}
	if cmd.Path, err = findProgram(cmd.Args[0]); err != nil {
		return err
	}
	cmd.Err = nil
	return cmd.Start()
}

// waitOrTerminate is the exit status of a child that closed its terminal, negative for a signal. It ends a child that
// still runs.
func waitOrTerminate(pid int) int {
	var status syscall.WaitStatus
	wait := func(options int) int {
		for {
			done, err := syscall.Wait4(pid, &status, options, nil)
			if err != syscall.EINTR {
				return done
			}
		}
	}
	if wait(syscall.WNOHANG) == 0 {
		syscall.Kill(pid, syscall.SIGTERM)
		wait(0)
	}
	if status.Signaled() {
		return -int(status.Signal())
	}
	return status.ExitStatus()
}

// decodeReplacing is bytes.decode("utf-8", "replace"): one U+FFFD for each broken sequence, not for each byte of it.
func decodeReplacing(data []byte) string {
	if utf8.Valid(data) {
		return string(data)
	}
	var b strings.Builder
	for len(data) > 0 {
		r, size := utf8.DecodeRune(data)
		if r == utf8.RuneError && size == 1 {
			// The longest start of a sequence that more bytes could have completed.
			for size < len(data) && size < 4 && data[size]&0xC0 == 0x80 && !utf8.FullRune(data[:size]) && !utf8.FullRune(data[:size+1]) {
				size++
			}
		}
		b.WriteRune(r)
		data = data[size:]
	}
	return b.String()
}
