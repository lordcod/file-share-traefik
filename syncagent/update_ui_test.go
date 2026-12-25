package main

import (
	"context"
	"errors"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestUpdateControllerConsentAndIdleGuard(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	a := &agent{csrf: "test-csrf", state: publicState{Phase: "ready"}}
	info := &UpdateInfo{Version: "0.2.7"}
	var downloads, installs atomic.Int32
	u := &updateController{ctx: ctx, agent: a, available: info,
		state:     updateUIState{Installed: true, Version: "0.2.6", AvailableVersion: info.Version},
		prefsPath: filepath.Join(t.TempDir(), "updates.json"),
		download: func(context.Context, UpdateInfo) (VerifiedUpdate, error) {
			downloads.Add(1)
			return VerifiedUpdate{}, nil
		},
		install: func(_ context.Context, _ *agent, _ VerifiedUpdate, confirmed bool) error {
			if !confirmed {
				return errors.New("no consent")
			}
			installs.Add(1)
			return errors.New("synthetic failure")
		},
	}
	if err := u.beginInstall(true); err != nil || downloads.Load() != 0 {
		t.Fatal("auto install without consent", err)
	}
	if err := u.setAuto(true); err != nil || !loadAutoUpdate(u.prefsPath) {
		t.Fatal("cannot persist auto consent", err)
	}
	a.mu.Lock()
	a.state.Phase = "running"
	a.mu.Unlock()
	if err := u.beginInstall(true); err == nil || downloads.Load() != 0 {
		t.Fatal("active agent update allowed")
	}
	a.mu.Lock()
	a.state.Phase = "stopped"
	a.mu.Unlock()
	if err := u.beginInstall(true); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(2 * time.Second)
	for u.snapshot().Installing && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if installs.Load() != 1 || u.snapshot().Installing {
		t.Fatal("failure did not release updater")
	}
	if err := u.beginInstall(true); err != nil || downloads.Load() != 1 {
		t.Fatal("failed update loop retried indefinitely", err)
	}
	if err := u.setAuto(false); err != nil || loadAutoUpdate(u.prefsPath) {
		t.Fatal("disable not persisted", err)
	}
	for _, tc := range []struct {
		origin, csrf, body string
		status             int
	}{
		{"https://other.invalid", "test-csrf", `{"Confirmed":true}`, 403},
		{"http://" + uiAddress, "wrong", `{"Confirmed":true}`, 403},
		{"http://" + uiAddress, "test-csrf", `{"Confirmed":false}`, 400},
		{"http://" + uiAddress, "test-csrf", `{"Confirmed":true,"Path":"evil.exe"}`, 400},
	} {
		r := httptest.NewRequest("POST", "http://"+uiAddress+"/updates/install", strings.NewReader(tc.body))
		r.Header.Set("Origin", tc.origin)
		r.Header.Set("X-CSRF-Token", tc.csrf)
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		u.ServeHTTP(w, r)
		if w.Code != tc.status {
			t.Fatalf("status %d want %d", w.Code, tc.status)
		}
	}
	if installs.Load() != 1 {
		t.Fatal("unauthorized update execution")
	}
}
