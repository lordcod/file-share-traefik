//go:build !windows

package main

import "testing"

func TestProtocolRegistrationExplicitlyWindowsOnly(t *testing.T) {
	if err := RegisterConnectProtocol("/bin/true"); err == nil {
		t.Fatal("non-Windows registration must be unsupported")
	}
}
