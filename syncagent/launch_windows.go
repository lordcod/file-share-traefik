//go:build windows

package main

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

const connectRegistryKey = `HKCU\Software\Classes\swimtab-sync`

// WindowsProtocolCommand uses the exact quoted Windows command format:
// "C:\Path With Spaces\SwimTab Sync.exe" "%1"
// Windows replaces %1 with the custom-protocol URI. On receipt, the program
// must call ParseConnectURI and never emit the URI to logs or error text.
func WindowsProtocolCommand(executablePath string) (string, error) {
	if executablePath == "" || strings.TrimSpace(executablePath) != executablePath ||
		strings.ContainsAny(executablePath, "\"\r\n\x00") || !filepath.IsAbs(executablePath) {
		return "", errors.New("invalid executable path for protocol registration")
	}
	return `"` + executablePath + `" "%1"`, nil
}

type protocolRegRunner func(args ...string) error

// registerConnectProtocolWith is injected in tests. No test calls reg.exe.
// The only modified registry subtree is this user's protocol association;
// it does not touch Run/RunOnce/startup settings or machine-wide HKLM keys.
func registerConnectProtocolWith(executablePath string, run protocolRegRunner) error {
	command, err := WindowsProtocolCommand(executablePath)
	if err != nil {
		return err
	}
	steps := [][]string{
		{"ADD", connectRegistryKey, "/ve", "/t", "REG_SZ", "/d", "URL:SwimTab Sync", "/f"},
		{"ADD", connectRegistryKey, "/v", "URL Protocol", "/t", "REG_SZ", "/d", "", "/f"},
		{"ADD", connectRegistryKey + `\DefaultIcon`, "/ve", "/t", "REG_SZ", "/d", `"` + executablePath + `",0`, "/f"},
		{"ADD", connectRegistryKey + `\shell\open\command`, "/ve", "/t", "REG_SZ", "/d", command, "/f"},
	}
	for _, args := range steps {
		if err := run(args...); err != nil {
			// Do not return reg.exe's stderr: command execution failures could
			// potentially include user-controlled values in an error message.
			return fmt.Errorf("failed to register SwimTab protocol in current user registry")
		}
	}
	return nil
}

// RegisterConnectProtocol registers the custom URL handler for the current
// Windows user. It is safe to call on ordinary EXE startup (idempotent).
// Do not call it from an installer elevated under a different user account.
func RegisterConnectProtocol(executablePath string) error {
	return registerConnectProtocolWith(executablePath, func(args ...string) error {
		cmd := exec.Command("reg.exe", args...)
		cmd.Stdin = nil
		cmd.Stdout = nil
		cmd.Stderr = nil
		return cmd.Run()
	})
}

// RegisterCurrentConnectProtocol registers the location of this running EXE.
func RegisterCurrentConnectProtocol() error {
	executablePath, err := os.Executable()
	if err != nil {
		return errors.New("cannot locate SwimTab Sync executable")
	}
	return RegisterConnectProtocol(executablePath)
}
