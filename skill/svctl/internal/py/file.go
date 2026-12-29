package py

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"syscall"
	"unicode/utf8"
)

// UnicodeError is a UnicodeDecodeError. It is a ValueError and no OSError.
type UnicodeError struct{ Path string }

func (e *UnicodeError) Error() string { return "UnicodeDecodeError: " + e.Path + " is not UTF-8" }

// OSError shows an error of package os as str() of Python's OSError does: [Errno 2] No such file or directory: 'x'.
func OSError(err error) string {
	var errno syscall.Errno
	if !errors.As(err, &errno) {
		return err.Error()
	}
	text := errno.Error()
	if text != "" {
		text = string(text[0]-'a'+'A') + text[1:]
	}
	var path *fs.PathError
	var link *os.LinkError
	switch {
	case errors.As(err, &path):
		return fmt.Sprintf("[Errno %d] %s: %s", int(errno), text, Repr(path.Path))
	case errors.As(err, &link):
		return fmt.Sprintf("[Errno %d] %s: %s -> %s", int(errno), text, Repr(link.Old), Repr(link.New))
	}
	return fmt.Sprintf("[Errno %d] %s", int(errno), text)
}

// ReadText is Path(path).read_text(encoding="utf-8").
func ReadText(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	if !utf8.Valid(data) {
		return "", &UnicodeError{path}
	}
	return Newlines.Replace(string(data)), nil
}

// Exists, IsDir, and IsFile are the functions of os.path, which follow symlinks.
func Exists(path string) bool { _, err := os.Stat(path); return err == nil }
func IsDir(path string) bool  { info, err := os.Stat(path); return err == nil && info.IsDir() }
func IsFile(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.Mode().IsRegular()
}
