//go:build !windows

package main

import "context"

// On Linux and macOS the agent keeps its local web UI without a background tray.
func startTray(context.Context, func(), func(), func(), func() string) (func(), error) {
	return func() {}, nil
}
