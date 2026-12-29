package supervisor

import (
	"os"
	"syscall"
	"time"
)

// birthTime is st_birthtime.
func birthTime(info os.FileInfo) time.Time {
	stat := info.Sys().(*syscall.Stat_t)
	return time.Unix(stat.Birthtimespec.Unix())
}
