//go:build windows

package main

import (
	"errors"
	"reflect"
	"strings"
	"testing"
)

func TestWindowsProtocolCommandQuotesLongUnicodePath(t *testing.T) {
	for _, path := range []string{
		`C:\Program Files\SwimTab Sync\SwimTab Sync.exe`,
		`C:\Users\Пользователь\Загрузки\SwimTab Sync.exe`,
		`C:\Users\public\Apps\SwimTab.exe`,
	} {
		cmd, err := WindowsProtocolCommand(path)
		if err != nil || cmd != `"`+path+`" "%1"` {
			t.Fatalf("bad protocol command for path with spaces/unicode: %v", err)
		}
	}
	for _, invalid := range []string{
		"", "SwimTab.exe", `.\SwimTab.exe`,
		`C:\Some "folder"\SwimTab.exe`,
		"C:\\SwimTab.exe\n", " C:\\SwimTab.exe", "C:\\SwimTab.exe ",
		"C:\\SwimTab.exe\x00",
	} {
		if _, err := WindowsProtocolCommand(invalid); err == nil {
			t.Error("non-canonical executable path accepted")
		}
	}
}

func TestWindowsProtocolRegistrationPlanIsUserOnlyAndIdempotent(t *testing.T) {
	exe := `C:\Users\Пользователь\Local Apps\SwimTab Sync.exe`
	var calls [][]string
	runner := func(args ...string) error {
		calls = append(calls, append([]string(nil), args...))
		return nil
	}
	if err := registerConnectProtocolWith(exe, runner); err != nil {
		t.Fatal(err)
	}
	if len(calls) != 4 {
		t.Fatalf("expected 4 per-user registration writes, got %d", len(calls))
	}
	for _, args := range calls {
		if len(args) < 8 || args[0] != "ADD" || !strings.HasPrefix(args[1], connectRegistryKey) ||
			!strings.Contains(strings.Join(args, "|"), "/f") || strings.Contains(args[1], `\Run`) ||
			strings.Contains(args[1], "HKLM") || strings.Contains(args[1], "RunOnce") {
			t.Fatalf("unsafe registry operation")
		}
	}
	want := []string{"ADD", connectRegistryKey + `\shell\open\command`, "/ve", "/t", "REG_SZ",
		"/d", `"` + exe + `" "%1"`, "/f"}
	if !reflect.DeepEqual(calls[3], want) {
		t.Fatal("protocol command must pass quoted executable and quoted URI argument")
	}
	if got := calls[2][6]; got != `"`+exe+`",0` {
		t.Fatal("protocol icon path must be quoted when EXE path contains spaces")
	}
	first := append([][]string(nil), calls...)
	calls = nil
	if err := registerConnectProtocolWith(exe, runner); err != nil || !reflect.DeepEqual(first, calls) {
		t.Fatal("registration must be deterministic and repeatable")
	}
}

func TestWindowsProtocolRegistrationDoesNotWriteRegistryOnInvalidPath(t *testing.T) {
	called := 0
	err := registerConnectProtocolWith("not-absolute.exe", func(...string) error {
		called++
		return nil
	})
	if err == nil || called != 0 {
		t.Fatal("invalid executable path must never touch registry")
	}
}

func TestWindowsProtocolRegistrationErrorsAreSanitized(t *testing.T) {
	callCount := 0
	err := registerConnectProtocolWith(`C:\Apps\SwimTab.exe`, func(args ...string) error {
		callCount++
		return errors.New("sensitive process info: " + strings.Join(args, "|"))
	})
	if err == nil || callCount != 1 || strings.Contains(err.Error(), "sensitive process info") ||
		strings.Contains(err.Error(), `C:\Apps\SwimTab.exe`) {
		t.Fatal("registry errors must never echo executable path or sensitive command values")
	}
}
