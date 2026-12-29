package supervisor

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/locations"
	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

const (
	vaultDir       = "vault"
	dashboardNote  = "Supervisor.md"
	templatesDir   = "_templates"
	attachmentsDir = "_attachments/supervisor"
	// The plugin's settings, where the user sets the folders of the figures and explainer pages of each root
	// (`attachments` / `explainers`: {root: folder}).
	// ponytail: assumes the default config folder .obsidian; read it from the vault if someone changes it.
	pluginData = ".obsidian/plugins/session-supervisor/data.json"
)

var (
	// The image formats Obsidian embeds with `![[...]]`.
	imageExts = []string{".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
)

func nowText() string { return py.ISO(Now()) }

func readJSON(path string) (any, error) {
	text, err := py.ReadText(path)
	if err != nil {
		return nil, err
	}
	return py.Decode(text)
}

func writeTmp(dir, text string) (string, error) {
	encodable(text)
	f, err := os.CreateTemp(dir, ".tmp-*.part")
	if err != nil {
		return "", err
	}
	_, err = f.WriteString(text)
	if err == nil {
		err = f.Sync()
	}
	if closed := f.Close(); err == nil {
		err = closed
	}
	if err != nil {
		os.Remove(f.Name())
		return "", err
	}
	return f.Name(), nil
}

func writeAtomic(path, text string) error {
	tmp, err := writeTmp(py.Dir(py.AbsPath(path)), text)
	if err != nil {
		return err
	}
	// os.Rename has an error of its own for a directory.
	if err := syscall.Rename(tmp, path); err != nil {
		return &os.LinkError{Op: "rename", Old: tmp, New: path, Err: err}
	}
	return nil
}

func writeState(path string, state *Obj) (*Obj, error) {
	if err := writeAtomic(path, serialize(state)); err != nil {
		return nil, err
	}
	return py.Obj("rev", state.At("rev")), nil
}

// withDirLock runs f while it holds the exclusive lock of the directory, which state_tool.py takes as well.
func withDirLock(dir string, f func() error) error {
	lock, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer lock.Close()
	for {
		if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX); !errors.Is(err, syscall.EINTR) {
			break
		}
	}
	if err != nil {
		return err
	}
	return f()
}

// vaultLocations is (vault, dashboard, templates) from `## Locations`: the vault's absolute path, and the dashboard note
// and the template folder relative to it. Without `vault` the vault is <dir>/vault.
func vaultLocations(dir string) (vault, dashboard, templates string, err error) {
	sup := py.AbsPath(dir)
	text, err := claudeMDText(py.Join(sup, "CLAUDE.md"))
	if err != nil {
		return "", "", "", err
	}
	values, problems := parseLocations(text)
	if len(problems) > 0 {
		return "", "", "", failLines(problems)
	}
	vault = py.Join(sup, vaultDir)
	if value, ok := values["vault"]; ok {
		vault = locations.Real(value)
		defaults := defaultLocations(sup)
		for _, key := range locationKeys {
			root, ok := values[key]
			if !ok {
				root = defaults[key]
			}
			if root = locations.Real(root); cwdsOverlap(vault, root) {
				return "", "", "", fail("vault %s and %s %s are nested", vault, key, root)
			}
		}
	}
	dashboard, templates = dashboardNote, templatesDir
	if root, ok := values["root"]; ok {
		dashboard = root + "/" + dashboardNote
	}
	if value, ok := values["dashboard"]; ok {
		dashboard = value
	}
	if value, ok := values["templates"]; ok {
		templates = value
	}
	return vault, dashboard, templates, nil
}

// notesRoot is the folder of the supervisor's notes (<vault>/<root>, or the vault without root), root ("" without it),
// and the resolved reference file (nil without it), which lies outside both <dir> and notes.
func notesRoot(dir string) (notes, root string, reference any, err error) {
	sup := py.AbsPath(dir)
	vault, _, _, err := vaultLocations(sup)
	if err != nil {
		return "", "", nil, err
	}
	text, err := claudeMDText(py.Join(sup, "CLAUDE.md"))
	if err != nil {
		return "", "", nil, err
	}
	values, _ := parseLocations(text)
	notes, root = vault, values["root"]
	if root != "" {
		notes = py.Join(vault, root)
	}
	if value, ok := values["reference"]; ok {
		file := locations.Real(value)
		if locations.Under(file, sup) || locations.Under(file, notes) {
			return "", "", nil, fail("reference %s must be outside the supervisor directory %s and the notes folder %s", file, sup, notes)
		}
		reference = file
	}
	return notes, root, reference, nil
}

// vaultIndex is indexVault of the notes configured for this supervisor directory.
func vaultIndex(statePath string) (notes string, texts, uids *Obj, err error) {
	sup := py.Dir(py.AbsPath(statePath))
	_, dashboard, templates, err := vaultLocations(sup)
	if err != nil {
		return "", nil, nil, err
	}
	notes, root, _, err := notesRoot(sup)
	if err != nil {
		return "", nil, nil, err
	}
	if root != "" {
		if !py.IsDir(notes) {
			return "", nil, nil, fmt.Errorf("notes folder %s (root %s) does not exist", notes, py.Repr(root))
		}
		dashboard, templates = below(root, dashboard), below(root, templates)
	}
	texts, uids = indexVault(notes, dashboard, templates)
	return notes, texts, uids, nil
}

// below is path relative to root, "" (which no note has) when it lies elsewhere.
func below(root, path string) string {
	if rel, ok := strings.CutPrefix(path, root+"/"); ok {
		return rel
	}
	return ""
}

func newNotePath(uid string) string {
	return fmt.Sprintf("%s/%s/%s.md", py.Slice(uid, 0, 4), py.Slice(uid, 4, 6), uid)
}

// indexVault is ({path: text}, {uid: [path]}) of the vault's notes, without the template folder, hidden folders, and the
// dashboard note. The files of a folder come before its folders. Folders that are symlinks are not followed.
func indexVault(vault, dashboard, templates string) (texts, uids *Obj) {
	texts, uids = py.NewObject(), py.NewObject()
	var walk func(folder string)
	walk = func(folder string) {
		entries, err := os.ReadDir(filepath.Join(vault, folder))
		if err != nil {
			return
		}
		var dirs []string
		for _, entry := range entries {
			rel := py.Join(folder, entry.Name())
			path := py.Join(vault, rel)
			if entry.IsDir() {
				dirs = append(dirs, rel)
				continue
			}
			if !strings.HasSuffix(rel, ".md") || rel == dashboard || entry.Type()&os.ModeSymlink != 0 && py.IsDir(path) {
				continue
			}
			text, err := py.ReadText(path)
			if err != nil {
				continue
			}
			texts.Set(rel, text)
			props, _, _ := parseFrontmatter(text)
			if uid := props.S("uid"); uid != "" {
				uids.Set(uid, append(uids.L(uid), rel))
			}
		}
		for _, rel := range dirs {
			if !strings.HasPrefix(py.Base(rel), ".") && rel != templates {
				walk(rel)
			}
		}
	}
	walk("")
	return texts, uids
}

func notesByUID(texts, uids *Obj) *Obj {
	notes := py.NewObject()
	for _, uid := range uids.Keys() {
		notes.Set(uid, texts.At(uids.L(uid)[0].(string)))
	}
	return notes
}

func writeNote(path, text string) error {
	if err := makeDirs(py.Dir(path)); err != nil {
		return err
	}
	return writeAtomic(path, text)
}

// loadView is the domain view of a v3 state.json joined with its vault notes. An unreadable vault counts as empty, and
// without strictVault so do invalid settings.
func loadView(statePath string, strictVault bool) (*Obj, error) {
	v, err := readJSON(statePath)
	if err != nil {
		return nil, err
	}
	if err := requireV3(v, statePath); err != nil {
		return nil, err
	}
	_, texts, uids, err := vaultIndex(statePath)
	if err != nil {
		var invalid *StateError
		if !isOSError(err) && (strictVault || !errors.As(err, &invalid)) {
			return nil, err
		}
		texts, uids = py.NewObject(), py.NewObject()
	}
	return joinView(v.(*Obj), notesByUID(texts, uids)), nil
}
