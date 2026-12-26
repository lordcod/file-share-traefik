//go:build windows

package main

import (
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"syscall"
	"unsafe"
)

type dataBlob struct {
	size uint32
	data *byte
}

var crypt32 = syscall.NewLazyDLL("crypt32.dll")
var kernel32 = syscall.NewLazyDLL("kernel32.dll")
var advapi32 = syscall.NewLazyDLL("advapi32.dll")

func dpapi(input []byte, encrypt bool) ([]byte, error) {
	if len(input) == 0 {
		return nil, errors.New("empty DPAPI input")
	}
	in := dataBlob{uint32(len(input)), &input[0]}
	var out dataBlob
	name := "CryptUnprotectData"
	if encrypt {
		name = "CryptProtectData"
	}
	result, _, err := crypt32.NewProc(name).Call(uintptr(unsafe.Pointer(&in)), 0, 0, 0, 0, 1, uintptr(unsafe.Pointer(&out))) // CRYPTPROTECT_UI_FORBIDDEN; current user, not machine
	runtime.KeepAlive(input)
	if result == 0 {
		return nil, err
	}
	defer kernel32.NewProc("LocalFree").Call(uintptr(unsafe.Pointer(out.data)))
	if out.data == nil || out.size == 0 || out.size > 1<<20 {
		return nil, errors.New("invalid DPAPI output")
	}
	native := unsafe.Slice(out.data, int(out.size))
	resultBytes := append([]byte(nil), native...)
	clear(native)
	return resultBytes, nil
}
func platformStore() (pairingStore, error) {
	root := os.Getenv("LOCALAPPDATA")
	if root == "" || !filepath.IsAbs(root) {
		return nil, errors.New("LocalAppData unavailable")
	}
	return configStore{path: filepath.Join(root, "SwimTab", "LiveInfo", "pairing.bin"), protect: func(b []byte) ([]byte, error) { return dpapi(b, true) }, unprotect: func(b []byte) ([]byte, error) { return dpapi(b, false) }}, nil
}

func platformGlobalStore() (globalKeyStore, error) {
	root := os.Getenv("LOCALAPPDATA")
	if root == "" || !filepath.IsAbs(root) {
		return nil, errors.New("LocalAppData unavailable")
	}
	return globalConfigStore{configStore{path: filepath.Join(root, "SwimTab", "LiveInfo", "ftp-session.bin"), protect: func(b []byte) ([]byte, error) { return dpapi(b, true) }, unprotect: func(b []byte) ([]byte, error) { return dpapi(b, false) }}}, nil
}

const startupName = "SwimTabLiveInfo"

func openRunKey(access uint32) (syscall.Handle, error) {
	path, _ := syscall.UTF16PtrFromString("Software\\Microsoft\\Windows\\CurrentVersion\\Run")
	var key syscall.Handle
	err := syscall.RegOpenKeyEx(syscall.HKEY_CURRENT_USER, path, 0, access, &key)
	return key, err
}
func startupEnabled() (bool, error) {
	key, err := openRunKey(syscall.KEY_QUERY_VALUE)
	if err == syscall.ERROR_FILE_NOT_FOUND {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	defer syscall.RegCloseKey(key)
	name, _ := syscall.UTF16PtrFromString(startupName)
	var size uint32
	err = syscall.RegQueryValueEx(key, name, nil, nil, nil, &size)
	if err == syscall.ERROR_FILE_NOT_FOUND {
		return false, nil
	}
	return err == nil, err
}
func setStartup(enabled bool) error {
	key, err := openRunKey(syscall.KEY_SET_VALUE)
	if err == syscall.ERROR_FILE_NOT_FOUND && !enabled {
		return nil
	}
	if err != nil {
		return err
	}
	defer syscall.RegCloseKey(key)
	name, _ := syscall.UTF16PtrFromString(startupName)
	if !enabled {
		r, _, _ := advapi32.NewProc("RegDeleteValueW").Call(uintptr(key), uintptr(unsafe.Pointer(name)))
		if r == 0 || r == 2 {
			return nil
		}
		return syscall.Errno(r)
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	command, err := syscall.UTF16FromString("\"" + exe + "\" --no-open")
	if err != nil {
		return err
	}
	r, _, _ := advapi32.NewProc("RegSetValueExW").Call(uintptr(key), uintptr(unsafe.Pointer(name)), 0, syscall.REG_SZ, uintptr(unsafe.Pointer(&command[0])), uintptr(len(command)*2))
	runtime.KeepAlive(command)
	if r != 0 {
		return syscall.Errno(r)
	}
	return nil
}
