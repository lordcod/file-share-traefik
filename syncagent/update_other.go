//go:build !windows

package main

import (
	"context"
)

// Automatic setup upgrades are only available for the per-user Windows build.
func UpdateInstalled() bool { return false }

func launchVerifiedUpdateInstaller(context.Context, string) error { return ErrUpdateNotInstalled }
