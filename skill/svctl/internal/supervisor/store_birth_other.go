//go:build !darwin

package supervisor

import (
	"os"
	"time"
)

// birthTime is st_mtime, because Python has no st_birthtime here.
func birthTime(info os.FileInfo) time.Time { return info.ModTime() }
