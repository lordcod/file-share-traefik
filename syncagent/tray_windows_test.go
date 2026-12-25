//go:build windows

package main

import (
	"context"
	"strings"
	"sync/atomic"
	"testing"
	"time"
	"unicode/utf16"
)

func TestTrayUTF16DoesNotSplitSurrogates(t *testing.T) {
	value := strings.Repeat("ж", 125) + "🏊" + "x"
	chars := trayUTF16(value, 128)
	if len(chars) != 128 || chars[len(chars)-1] != 0 {
		t.Fatal("notification tooltip must fit the 128-wide-char buffer and end with NUL")
	}
	if decoded := string(utf16.Decode(chars[:127])); decoded != strings.Repeat("ж", 125)+"🏊" {
		t.Fatalf("tooltip truncated a Unicode code point: %q", decoded)
	}
	if got := trayStatus(nil); got == "" {
		t.Fatal("tooltip status must have a meaningful default")
	}
	if got := trayStatus(func() string { panic("not available") }); got != "Статус временно недоступен" {
		t.Fatalf("panic in status callback must not crash Win32 message loop: %q", got)
	}
}

func TestTrayWindowLifecycle(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var opened atomic.Int32
	cleanup, err := startTray(ctx,
		func() { opened.Add(1) },
		func() {}, func() {}, func() string { return "Ожидает подключения" })
	if err != nil {
		// Headless CI Windows runners may have no Explorer notification area.
		t.Skipf("notification area unavailable in this Windows session: %v", err)
	}
	defer cleanup()

	var window uintptr
	trayWindows.Range(func(key, _ any) bool {
		window = key.(uintptr)
		return false
	})
	if window == 0 {
		t.Fatal("no hidden window registered")
	}
	if ok, _, _ := trayPostMessage.Call(window, wmTrayNotify, trayIconID, wmLButtonDblClk); ok == 0 {
		t.Fatal("cannot deliver notification area double-click message")
	}
	deadline := time.After(2 * time.Second)
	for opened.Load() == 0 {
		select {
		case <-deadline:
			t.Fatal("tray double-click did not invoke Open local UI callback")
		default:
			time.Sleep(5 * time.Millisecond)
		}
	}

	cancel()
	finished := make(chan struct{})
	go func() {
		cleanup()
		close(finished)
	}()
	select {
	case <-finished:
	case <-time.After(5 * time.Second):
		t.Fatal("tray cleanup did not return after cancel")
	}
	if alive, _, _ := trayIsWindow.Call(window); alive != 0 {
		t.Fatal("tray window survives cancellation")
	}
}

func TestTrayAlreadyCanceled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if cleanup, err := startTray(ctx, nil, nil, nil, nil); err == nil || cleanup != nil {
		t.Fatalf("canceled context must not create tray (cleanup provided: %t; error: %v)", cleanup != nil, err)
	}
}
