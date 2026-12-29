package py

import (
	"os"
	"os/user"
	"strings"
	"syscall"
)

// Join is os.path.join of two parts.
func Join(a, b string) string {
	switch {
	case strings.HasPrefix(b, "/"):
		return b
	case a == "" || strings.HasSuffix(a, "/"):
		return a + b
	}
	return a + "/" + b
}

func Base(path string) string { return path[strings.LastIndexByte(path, '/')+1:] }

// Dir is os.path.dirname.
func Dir(path string) string {
	head := path[:strings.LastIndexByte(path, '/')+1]
	if trimmed := strings.TrimRight(head, "/"); trimmed != "" {
		return trimmed
	}
	return head
}

// NormPath is os.path.normpath, which keeps exactly two leading slashes.
func NormPath(path string) string {
	if path == "" {
		return "."
	}
	root := ""
	if strings.HasPrefix(path, "/") {
		root = "/"
		if strings.HasPrefix(path, "//") && !strings.HasPrefix(path, "///") {
			root = "//"
		}
	}
	var parts []string
	for _, part := range strings.Split(path, "/") {
		if part == "" || part == "." {
			continue
		}
		if part != ".." || root == "" && len(parts) == 0 || len(parts) > 0 && parts[len(parts)-1] == ".." {
			parts = append(parts, part)
		} else if len(parts) > 0 {
			parts = parts[:len(parts)-1]
		}
	}
	if out := root + strings.Join(parts, "/"); out != "" {
		return out
	}
	return "."
}

// cwd is os.getcwd: the physical directory, not $PWD, which os.Getwd prefers.
func cwd() string {
	dir, _ := syscall.Getwd()
	return dir
}

// AbsPath is os.path.abspath.
func AbsPath(path string) string {
	if !strings.HasPrefix(path, "/") {
		path = Join(cwd(), path)
	}
	return NormPath(path)
}

// ExpandUser is os.path.expanduser. An unknown ~user stays as it is.
func ExpandUser(path string) string {
	if !strings.HasPrefix(path, "~") {
		return path
	}
	name, rest := path[1:], ""
	if i := strings.IndexByte(path, '/'); i >= 0 {
		name, rest = path[1:i], path[i:]
	}
	home := ""
	if name == "" {
		var set bool
		if home, set = os.LookupEnv("HOME"); !set {
			u, err := user.Current()
			if err != nil {
				return path
			}
			home = u.HomeDir
		}
	} else {
		u, err := user.Lookup(name)
		if err != nil {
			return path
		}
		home = u.HomeDir
	}
	if out := strings.TrimRight(home, "/") + rest; out != "" {
		return out
	}
	return "/"
}

// RealPath is os.path.realpath: it resolves the symlinks that exist and keeps the rest of a path that does not.
func RealPath(path string) string {
	resolved := map[string]*string{} // nil while a symlink is being resolved
	var walk func(base, rest string) string
	walk = func(base, rest string) string {
		if strings.HasPrefix(rest, "/") {
			base = "/"
		}
		for _, name := range strings.Split(rest, "/") {
			switch name {
			case "", ".":
				continue
			case "..":
				if base = base[:strings.LastIndexByte(base, '/')]; base == "" {
					base = "/"
				}
				continue
			}
			next := Join(base, name)
			info, err := os.Lstat(next)
			if err != nil || info.Mode()&os.ModeSymlink == 0 {
				base = next
				continue
			}
			if target, seen := resolved[next]; seen {
				if target == nil { // a loop
					base = next
				} else {
					base = *target
				}
				continue
			}
			target, err := os.Readlink(next)
			if err != nil {
				base = next
				continue
			}
			resolved[next] = nil
			base = walk(base, target)
			result := base
			resolved[next] = &result
		}
		return base
	}
	return walk(cwd(), path)
}
