//go:build !windows

package main

import "errors"

func platformStore() (pairingStore, error) { return nil, errors.New("DPAPI available only on Windows") }
func platformGlobalStore() (globalKeyStore, error) {
	return nil, errors.New("DPAPI available only on Windows")
}
func startupEnabled() (bool, error) { return false, errors.New("Windows startup unavailable") }
func setStartup(bool) error         { return errors.New("Windows startup unavailable") }
