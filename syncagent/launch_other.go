//go:build !windows

package main

import "errors"

// The swimtab-sync:// association is currently registered only on Windows.
func RegisterConnectProtocol(string) error {
	return errors.New("swimtab-sync protocol registration requires Windows")
}

func RegisterCurrentConnectProtocol() error {
	return errors.New("swimtab-sync protocol registration requires Windows")
}
