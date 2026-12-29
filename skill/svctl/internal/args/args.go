// Package args parses the options of a subcommand as Python's argparse does: unambiguous abbreviations and
// --name=value are accepted, and a usage error ends with exit code 2.
package args

import (
	"fmt"
	"regexp"
	"slices"
	"strings"
)

// Option is `--name VALUE`.
type Option struct {
	Name     string
	Required bool
	Choices  []string
}

// Values holds the options that were given.
type Values map[string]string

// numberRE is what argparse takes as a negative number and not as an option.
var numberRE = regexp.MustCompile(`^-(?:\d+|\d*\.\d+)$`)

func isOption(arg string) bool {
	return len(arg) > 1 && arg[0] == '-' && !numberRE.MatchString(arg) && !strings.Contains(arg, " ")
}

func find(name string, options []Option) (Option, error) {
	var matches []string
	var found Option
	for _, o := range options {
		if o.Name == name {
			return o, nil
		}
		if len(name) > 2 && strings.HasPrefix(o.Name, name) {
			matches, found = append(matches, o.Name), o
		}
	}
	switch len(matches) {
	case 0:
		return found, fmt.Errorf("unrecognized arguments: %s", name)
	case 1:
		return found, nil
	}
	return found, fmt.Errorf("ambiguous option: %s could match %s", name, strings.Join(matches, ", "))
}

func Parse(argv []string, options []Option) (Values, error) {
	values := Values{}
	for i := 0; i < len(argv); i++ {
		name, value, inline := strings.Cut(argv[i], "=")
		if !strings.HasPrefix(name, "--") {
			return nil, fmt.Errorf("unrecognized arguments: %s", argv[i])
		}
		o, err := find(name, options)
		if err != nil {
			return nil, err
		}
		if !inline {
			if i+1 >= len(argv) || isOption(argv[i+1]) {
				return nil, fmt.Errorf("argument %s: expected one argument", o.Name)
			}
			i++
			value = argv[i]
		}
		if o.Choices != nil && !slices.Contains(o.Choices, value) {
			return nil, fmt.Errorf("argument %s: invalid choice: '%s' (choose from %s)", o.Name, value, strings.Join(o.Choices, ", "))
		}
		values[strings.TrimPrefix(o.Name, "--")] = value
	}
	var missing []string
	for _, o := range options {
		if _, ok := values[strings.TrimPrefix(o.Name, "--")]; o.Required && !ok {
			missing = append(missing, o.Name)
		}
	}
	if missing != nil {
		return nil, fmt.Errorf("the following arguments are required: %s", strings.Join(missing, ", "))
	}
	return values, nil
}
