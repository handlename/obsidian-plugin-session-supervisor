package locations

import (
	"maps"
	"os"
	"strings"
	"testing"
)

func TestParse(t *testing.T) {
	for _, c := range []struct {
		text   string
		want   map[string]string
		errors int
	}{
		{"# x\n- root: a\n## Locations\n- root: sv1\n<!--\n- name_prefix: Bad\n-->\n```\n- cache: /x\n```\n### y\n- name_prefix: work-\n## z\n- vault: rel\n",
			map[string]string{"root": "sv1", "name_prefix": "work-"}, 0},
		{"## Locations\n- vault: relative\n", nil, 1},
		{"## Locations\n- cache: /x\n- name_prefix: Bad\n", nil, 2},
	} {
		got, errors := Parse(c.text)
		if len(errors) != c.errors || c.errors == 0 && !maps.Equal(got, c.want) {
			t.Errorf("%q: %v, %q", c.text, got, errors)
		}
	}
}

func TestReadTellsUnusableSettings(t *testing.T) {
	dir := t.TempDir()
	settings, err := Read(dir)
	if err != nil || settings.NamePrefix() != "" {
		t.Fatalf("without CLAUDE.md: %v, %v", settings, err)
	}
	if err := os.WriteFile(dir+"/CLAUDE.md", []byte("## Locations\n- name_prefix: Bad\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := Read(dir); !Unusable(err) || !strings.Contains(err.Error(), "name_prefix") {
		t.Errorf("a wrong value: %v", err)
	}
}
