// Package args parses the options of a subcommand as Python's argparse does: unambiguous abbreviations and
// --name=value are accepted, and a usage error ends with exit code 2.
package args

import (
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// Kind is what an option takes.
type Kind int

const (
	Text   Kind = iota // one value; the last one given counts
	Flag               // none
	Number             // an integer
	Float
	Append      // one value; each one given counts
	AppendLists // any number of values; each time it is given makes a list
	Positional  // a value without a name
)

// Option is one option, or a positional argument (whose name has no dashes).
type Option struct {
	Name     string
	Kind     Kind
	Required bool
	Choices  []string
	Default  any // for Number (int) and Float (float64)
	// Group names a set of options that exclude each other. One of a Required group must be given.
	Group string
}

// Values holds the options that were given, by name without the dashes.
type Values map[string]any

// S is the text of an option, "" when it was not given; Given tells them apart.
func (v Values) S(name string) string { s, _ := v[name].(string); return s }

// V is the text of an option, nil when it was not given.
func (v Values) V(name string) any { return v[name] }

func (v Values) Given(name string) bool       { _, ok := v[name]; return ok }
func (v Values) Flag(name string) bool        { return v[name] == true }
func (v Values) Int(name string) int          { n, _ := v[name].(int); return n }
func (v Values) Float(name string) float64    { f, _ := v[name].(float64); return f }
func (v Values) List(name string) []string    { l, _ := v[name].([]string); return l }
func (v Values) Lists(name string) [][]string { l, _ := v[name].([][]string); return l }

// numberRE is what argparse takes as a negative number and not as an option.
var numberRE = regexp.MustCompile(`^-(?:\d+|\d*\.\d+)$`)

// isOption reports whether arg names an option, known or not. Text with a space is a value unless its name is known.
func isOption(arg string, options []Option) bool {
	if len(arg) < 2 || arg[0] != '-' {
		return false
	}
	name, _, _ := strings.Cut(arg, "=")
	if _, err := find(name, options); err == nil {
		return true
	}
	return !numberRE.MatchString(arg) && !strings.Contains(arg, " ")
}

func find(name string, options []Option) (Option, error) {
	var matches []string
	var found Option
	for _, o := range options {
		if o.Kind == Positional {
			continue
		}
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

// Parse finds the subcommand, the first argument, and reads its options.
func Parse(argv []string, commands map[string][]Option) (string, Values, error) {
	if len(argv) == 0 {
		return "", nil, fmt.Errorf("the following arguments are required: command")
	}
	options, ok := commands[argv[0]]
	if !ok {
		return "", nil, fmt.Errorf("argument command: invalid choice: '%s'", argv[0])
	}
	values, err := ParseOptions(argv[1:], options)
	if err != nil {
		err = fmt.Errorf("%s: %w", argv[0], err)
	}
	return argv[0], values, err
}

func ParseOptions(argv []string, options []Option) (Values, error) {
	values := Values{}
	groups := map[string]string{}
	var positionals []Option
	for _, o := range options {
		if o.Default != nil {
			values[key(o)] = o.Default
		}
		if o.Kind == Positional {
			positionals = append(positionals, o)
		}
	}
	onlyPositionals := false
	for i := 0; i < len(argv); i++ {
		if argv[i] == "--" && !onlyPositionals {
			onlyPositionals = true
			continue
		}
		if onlyPositionals || !isOption(argv[i], options) {
			if len(positionals) == 0 {
				return nil, fmt.Errorf("unrecognized arguments: %s", argv[i])
			}
			o := positionals[0]
			if o.Choices != nil && !slices.Contains(o.Choices, argv[i]) {
				return nil, fmt.Errorf("argument %s: invalid choice: '%s' (choose from %s)", o.Name, argv[i], strings.Join(o.Choices, ", "))
			}
			values[key(o)] = argv[i]
			positionals = positionals[1:]
			continue
		}
		name, value, inline := strings.Cut(argv[i], "=")
		if !strings.HasPrefix(name, "--") {
			return nil, fmt.Errorf("unrecognized arguments: %s", argv[i])
		}
		o, err := find(name, options)
		if err != nil {
			return nil, err
		}
		if o.Group != "" {
			if other, ok := groups[o.Group]; ok && other != o.Name {
				return nil, fmt.Errorf("argument %s: not allowed with argument %s", o.Name, other)
			}
			groups[o.Group] = o.Name
		}
		switch o.Kind {
		case Flag:
			if inline {
				return nil, fmt.Errorf("argument %s: ignored explicit argument '%s'", o.Name, value)
			}
			values[key(o)] = true
			continue
		case AppendLists:
			list := []string{}
			if inline {
				list = append(list, value)
			} else {
				for i+1 < len(argv) && !isOption(argv[i+1], options) {
					i++
					list = append(list, argv[i])
				}
			}
			values[key(o)] = append(values.Lists(key(o)), list)
			continue
		}
		if !inline {
			if i+1 >= len(argv) || isOption(argv[i+1], options) {
				return nil, fmt.Errorf("argument %s: expected one argument", o.Name)
			}
			i++
			value = argv[i]
		}
		if o.Choices != nil && !slices.Contains(o.Choices, value) {
			return nil, fmt.Errorf("argument %s: invalid choice: '%s' (choose from %s)", o.Name, value, strings.Join(o.Choices, ", "))
		}
		switch o.Kind {
		case Number:
			n, err := strconv.Atoi(strings.TrimSpace(value))
			if err != nil {
				return nil, fmt.Errorf("argument %s: invalid int value: '%s'", o.Name, value)
			}
			values[key(o)] = n
		case Float:
			f, err := strconv.ParseFloat(strings.TrimSpace(value), 64)
			if err != nil {
				return nil, fmt.Errorf("argument %s: invalid float value: '%s'", o.Name, value)
			}
			values[key(o)] = f
		case Append:
			values[key(o)] = append(values.List(key(o)), value)
		default:
			values[key(o)] = value
		}
	}
	var missing []string
	members := map[string][]string{}
	for _, o := range options {
		if _, ok := values[key(o)]; o.Group == "" && o.Required && !ok {
			missing = append(missing, o.Name)
		}
		if o.Group != "" && o.Required {
			members[o.Group] = append(members[o.Group], o.Name)
		}
	}
	if missing != nil {
		return nil, fmt.Errorf("the following arguments are required: %s", strings.Join(missing, ", "))
	}
	for group, names := range members {
		if _, ok := groups[group]; !ok {
			return nil, fmt.Errorf("one of the arguments %s is required", strings.Join(names, " "))
		}
	}
	return values, nil
}

func key(o Option) string { return strings.TrimPrefix(o.Name, "--") }
