//go:build windows

package main

import (
	"syscall"
	"unsafe"
)

func showLaunchError(message string) {
	title, _ := syscall.UTF16PtrFromString("SwimTab Live Info")
	body, err := syscall.UTF16PtrFromString(message)
	if err != nil {
		return
	}
	proc := syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW")
	_, _, _ = proc.Call(0, uintptr(unsafe.Pointer(body)), uintptr(unsafe.Pointer(title)), 0x10)
}
