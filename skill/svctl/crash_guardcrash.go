//go:build guardcrash

package main

import "os"

// Only the test of a crashing guard builds this file.
func init() {
	beforeGuard = func() {
		if os.Getenv("SVCTL_CRASH") == "fatal" {
			go func() { panic("crash outside the guard's goroutine") }()
			select {}
		}
		panic("crash in the guard")
	}
}
