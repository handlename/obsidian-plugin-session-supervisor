package supervisor

import (
	"os"
	"strconv"
	"syscall"
	"unsafe"
)

func openPTY() (master, slave *os.File, err error) {
	return openPTYWith(func(fd uintptr) (string, error) {
		var locked, number int32
		if err := ioctl(fd, syscall.TIOCSPTLCK, unsafe.Pointer(&locked)); err != nil {
			return "", err
		}
		if err := ioctl(fd, syscall.TIOCGPTN, unsafe.Pointer(&number)); err != nil {
			return "", err
		}
		return "/dev/pts/" + strconv.Itoa(int(number)), nil
	})
}
