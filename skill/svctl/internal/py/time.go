package py

import (
	"fmt"
	"strings"
	"time"
	"unicode/utf8"
)

// Time is a datetime, which may lack a time zone.
type Time struct {
	time.Time
	Naive bool
}

// digitsAt reads the n ASCII digits at the start of s.
func digitsAt(s string, n int) (value int, rest string, ok bool) {
	if len(s) < n {
		return 0, s, false
	}
	for i := range n {
		if s[i] < '0' || s[i] > '9' {
			return 0, s, false
		}
		value = value*10 + int(s[i]-'0')
	}
	return value, s[n:], true
}

// clock reads HH[:MM[:SS[.ffffff]]], also without the colons. more tells that something follows, which Python lets pass
// before a time zone.
func clock(s string) (out [3]int, micros int, more, ok bool) {
	colons := false
	for i := range out {
		if out[i], s, ok = digitsAt(s, 2); !ok {
			return out, 0, false, false
		}
		if i == 0 {
			colons = strings.HasPrefix(s, ":")
		}
		if len(s) <= 1 {
			return out, 0, s != "", true
		}
		switch {
		case colons && s[0] == ':':
			if i == 2 {
				return out, 0, false, false
			}
			s = s[1:]
			continue
		case s[0] == '.' || s[0] == ',':
			if i < 2 {
				return out, 0, false, false
			}
			s = s[1:]
		case colons:
			return out, 0, false, false
		default:
			continue
		}
		break
	}
	count := min(len(s), 6) // Python cuts to microseconds
	if micros, s, ok = digitsAt(s, count); !ok {
		return out, 0, false, false
	}
	for range 6 - count {
		micros *= 10
	}
	return out, micros, strings.TrimLeft(s, "0123456789") != "", true
}

// FromISO is datetime.fromisoformat for the calendar dates and times that appear in state.json and notes. It fails on
// week dates, which Python reads.
func FromISO(s string) (Time, error) {
	bad := fmt.Errorf("Invalid isoformat string: %s", Repr(s))
	year, rest, ok1 := digitsAt(s, 4)
	dashed := strings.HasPrefix(rest, "-")
	if dashed {
		rest = rest[1:]
	}
	month, rest, ok2 := digitsAt(rest, 2)
	if dashed {
		if !strings.HasPrefix(rest, "-") {
			return Time{}, bad
		}
		rest = rest[1:]
	}
	day, rest, ok3 := digitsAt(rest, 2)
	if !ok1 || !ok2 || !ok3 {
		return Time{}, bad
	}
	// Any one character separates the date from the time.
	_, size := utf8.DecodeRuneInString(rest)
	zone, naive, hms, micros := time.UTC, true, [3]int{}, 0
	if len(rest) > 0 && len(rest) == size {
		return Time{}, bad
	}
	if rest = rest[size:]; rest != "" {
		more, ok := false, false
		at := strings.IndexAny(rest, "+-Z")
		if at < 0 {
			hms, micros, more, ok = clock(rest)
			if !ok || more {
				return Time{}, bad
			}
		} else {
			hms, micros, _, ok = clock(rest[:at])
			if !ok || rest[at] == 'Z' && len(rest) > at+1 {
				return Time{}, bad
			}
			naive = false
			if rest[at] != 'Z' {
				offset, _, more, ok := clock(rest[at+1:])
				seconds := offset[0]*3600 + offset[1]*60 + offset[2]
				if !ok || more || seconds >= 24*3600 {
					return Time{}, bad
				}
				if rest[at] == '-' {
					seconds = -seconds
				}
				zone = time.FixedZone("", seconds)
			}
		}
	}
	t := time.Date(year, time.Month(month), day, hms[0], hms[1], hms[2], micros*1000, zone)
	if year < 1 || t.Month() != time.Month(month) || t.Day() != day || t.Hour() != hms[0] || t.Minute() != hms[1] || t.Second() != hms[2] {
		return Time{}, bad
	}
	return Time{t, naive}, nil
}

// ISO is t.astimezone().isoformat(timespec="seconds").
func ISO(t time.Time) string {
	if _, offset := t.Zone(); offset%60 != 0 {
		return t.Format("2006-01-02T15:04:05-07:00:00")
	}
	return t.Format("2006-01-02T15:04:05-07:00")
}

// Strftime knows the directives of the C locale that have a fixed meaning; another one raises ValueError.
func Strftime(t Time, format string) string {
	var b strings.Builder
	for i := 0; i < len(format); i++ {
		if format[i] != '%' || i+1 == len(format) {
			b.WriteByte(format[i])
			continue
		}
		i++
		switch format[i] {
		case 'Y':
			fmt.Fprintf(&b, "%d", t.Year())
		case 'm':
			b.WriteString(t.Format("01"))
		case 'd':
			b.WriteString(t.Format("02"))
		case 'H':
			b.WriteString(t.Format("15"))
		case 'M':
			b.WriteString(t.Format("04"))
		case 'S':
			b.WriteString(t.Format("05"))
		case 'I':
			b.WriteString(t.Format("03"))
		case 'p':
			b.WriteString(t.Format("PM"))
		case 'y':
			b.WriteString(t.Format("06"))
		case 'j':
			b.WriteString(t.Format("002"))
		case 'a':
			b.WriteString(t.Format("Mon"))
		case 'A':
			b.WriteString(t.Format("Monday"))
		case 'b', 'h':
			b.WriteString(t.Format("Jan"))
		case 'B':
			b.WriteString(t.Format("January"))
		case 'e':
			b.WriteString(t.Format("_2"))
		case 'F':
			b.WriteString(t.Format("2006-01-02"))
		case 'T', 'X':
			b.WriteString(t.Format("15:04:05"))
		case 'R':
			b.WriteString(t.Format("15:04"))
		case 'D', 'x':
			b.WriteString(t.Format("01/02/06"))
		case 'c':
			b.WriteString(t.Format("Mon Jan _2 15:04:05 2006"))
		case 'f':
			fmt.Fprintf(&b, "%06d", t.Nanosecond()/1000)
		case 'u':
			fmt.Fprintf(&b, "%d", (int(t.Weekday())+6)%7+1)
		case 'w':
			fmt.Fprintf(&b, "%d", int(t.Weekday()))
		case 's':
			fmt.Fprintf(&b, "%d", t.Unix())
		case 'z':
			if !t.Naive {
				b.WriteString(t.Format("-0700"))
			}
		case 'Z':
			if !t.Naive {
				if _, offset := t.Zone(); offset == 0 {
					b.WriteString("UTC")
				} else {
					b.WriteString("UTC" + t.Format("-07:00"))
				}
			}
		case 'V':
			_, week := t.ISOWeek()
			fmt.Fprintf(&b, "%02d", week)
		case 'G':
			year, _ := t.ISOWeek()
			fmt.Fprintf(&b, "%d", year)
		case 'U':
			fmt.Fprintf(&b, "%02d", (t.YearDay()+6-int(t.Weekday()))/7)
		case 'W':
			fmt.Fprintf(&b, "%02d", (t.YearDay()+6-(int(t.Weekday())+6)%7)/7)
		case 'n':
			b.WriteByte('\n')
		case 't':
			b.WriteByte('\t')
		case '%':
			b.WriteByte('%')
		default:
			b.WriteByte('%')
			b.WriteByte(format[i])
		}
	}
	return b.String()
}
