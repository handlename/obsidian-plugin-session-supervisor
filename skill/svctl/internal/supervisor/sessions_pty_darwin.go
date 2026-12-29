package supervisor

import (
	"bytes"
	"os"
	"syscall"
	"unsafe"
)

func openPTY() (master, slave *os.File, err error) {
	return openPTYWith(func(fd uintptr) (string, error) {
		var name [128]byte // the size that TIOCPTYGNAME is defined with
		if err := ioctl(fd, syscall.TIOCPTYGRANT, nil); err != nil {
			return "", err
		}
		if err := ioctl(fd, syscall.TIOCPTYUNLK, nil); err != nil {
			return "", err
		}
		if err := ioctl(fd, syscall.TIOCPTYGNAME, unsafe.Pointer(&name[0])); err != nil {
			return "", err
		}
		text, _, _ := bytes.Cut(name[:], []byte{0})
		return string(text), nil
	})
}
