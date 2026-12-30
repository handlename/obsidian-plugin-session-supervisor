package supervisor

import (
	"bytes"
	"errors"
	"io/fs"
	"os"
	"slices"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// pathText is str(Path(path)): without empty and `.` parts.
func pathText(path string) string {
	root := path[:len(path)-len(strings.TrimLeft(path, "/"))]
	if len(root) != 2 {
		root = root[:min(1, len(root))]
	}
	parts := slices.DeleteFunc(strings.Split(path, "/"), func(part string) bool { return part == "" || part == "." })
	if out := root + strings.Join(parts, "/"); out != "" {
		return out
	}
	return "."
}

func pathExists(path string) bool { _, err := os.Lstat(path); return err == nil } // os.path.lexists

// makeDirs is os.makedirs(path, exist_ok=True). os.MkdirAll reports a file in the way differently.
func makeDirs(path string) error {
	err := os.Mkdir(path, 0o777)
	if errors.Is(err, fs.ErrNotExist) && py.Dir(path) != path && py.Dir(path) != "" {
		if err := makeDirs(py.Dir(path)); err != nil {
			return err
		}
		err = os.Mkdir(path, 0o777)
	}
	if err != nil && py.IsDir(path) {
		return nil
	}
	return err
}

// installFile makes dest a copy of src and says what it did: exists, updated, or created.
func installFile(src, dest string) (string, error) {
	data, err := os.ReadFile(src)
	if err != nil {
		return "", err
	}
	status, mode := "created", os.FileMode(0o644)
	if info, err := os.Stat(dest); err == nil {
		mode = info.Mode().Perm()
		old, err := os.ReadFile(dest)
		if err != nil {
			return "", err
		}
		if bytes.Equal(old, data) {
			return "exists", nil
		}
		status = "updated"
	}
	// A hook may read the file at any moment, so it is replaced in one step.
	tmp, err := writeTmp(py.Dir(dest), string(data))
	if err != nil {
		return "", err
	}
	return status, errors.Join(os.Chmod(tmp, mode), os.Rename(tmp, dest))
}

// splitExt is os.path.splitext of a file name.
func splitExt(name string) (stem, ext string) {
	i := strings.LastIndexByte(name, '.')
	if i < 0 || strings.Trim(name[:i], ".") == "" {
		return name, ""
	}
	return name[:i], name[i:]
}

// markdownFiles is the *.md in folder, sorted; none when it cannot be read.
func markdownFiles(folder string) []string {
	entries, _ := os.ReadDir(folder)
	var out []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".md") {
			out = append(out, py.Join(folder, e.Name()))
		}
	}
	return out
}
