//go:build windows

package main

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"
)

const updateUninstallKey = `Software\Microsoft\Windows\CurrentVersion\Uninstall\{B9BEB9A6-3344-4B5E-9E2B-9B9A7F2D64C1}_is1`

// Current-user install must be verified by BOTH the hardcoded expected EXE
// location and the fixed Inno AppId uninstall entry. A portable EXE in
// Downloads cannot trigger the auto-updater or overwrite itself.
func UpdateInstalled() bool {
	root := os.Getenv("LOCALAPPDATA")
	if root == "" || !filepath.IsAbs(root) {
		return false
	}
	expected := filepath.Clean(filepath.Join(root, "Programs", "SwimTab Sync", "SwimTab-Sync.exe"))
	current, err := os.Executable()
	if err != nil || !strings.EqualFold(filepath.Clean(current), expected) {
		return false
	}
	fileInfo, err := os.Lstat(expected)
	if err != nil || !fileInfo.Mode().IsRegular() {
		return false
	}
	keyPath, err := syscall.UTF16PtrFromString(updateUninstallKey)
	if err != nil {
		return false
	}
	var key syscall.Handle
	if err := syscall.RegOpenKeyEx(syscall.HKEY_CURRENT_USER, keyPath, 0, syscall.KEY_QUERY_VALUE, &key); err != nil {
		return false
	}
	defer syscall.RegCloseKey(key)
	name, err := readUpdateRegString(key, "DisplayName")
	if err != nil || name != "SwimTab Sync" {
		return false
	}
	// Inno writes InstallLocation with a trailing slash. If present, verify it
	// matches the fixed per-user folder; never accept an arbitrary install dir.
	location, err := readUpdateRegString(key, "InstallLocation")
	if err == nil && location != "" &&
		!strings.EqualFold(filepath.Clean(location), filepath.Dir(expected)) {
		return false
	}
	return true
}

func readUpdateRegString(key syscall.Handle, name string) (string, error) {
	ptr, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		return "", err
	}
	var valueType, size uint32
	if err := syscall.RegQueryValueEx(key, ptr, nil, &valueType, nil, &size); err != nil {
		return "", err
	}
	if valueType != syscall.REG_SZ || size == 0 || size > 4096 || size%2 != 0 {
		return "", errors.New("invalid installed-app registry entry")
	}
	buf := make([]uint16, size/2)
	if err := syscall.RegQueryValueEx(key, ptr, nil, &valueType, (*byte)(unsafe.Pointer(&buf[0])), &size); err != nil {
		return "", err
	}
	return syscall.UTF16ToString(buf), nil
}

// The installer is a separately verified Inno package. No command shell,
// powershell, arbitrary arguments, process killing or direct EXE replacement.
// /ALLOWSTOPAGENT is safe here ONLY because InstallVerifiedUpdate has already
// confirmed explicit consent and reserved the idle agent's UI state.
func launchVerifiedUpdateInstaller(ctx context.Context, setupPath string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	cmd := exec.Command(setupPath,
		"/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/ALLOWSTOPAGENT", "/RESTARTAGENT")
	cmd.Dir = filepath.Dir(setupPath)
	cmd.Stdin = nil
	cmd.Stdout = nil
	cmd.Stderr = nil
	// This function runs in a controller goroutine. Wait for Inno so a failed
	// setup returns a nonnil error, releasing the update guard and allowing a
	// retry. Do NOT use CommandContext: the HTTP request or parent process may
	// end when the installer requests the agent's graceful /exit; that must
	// never kill or cancel the already-running Windows installer.
	if err := cmd.Run(); err != nil {
		return errors.New("установщик SwimTab Sync завершился с ошибкой")
	}
	return nil
}
