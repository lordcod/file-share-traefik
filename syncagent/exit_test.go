package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

func TestExitPreservesSavedResumeAndStartup(t *testing.T) {
	p := savedFixture()
	store := &fakePairStore{p: &p}
	var exits atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) {
		return p.Identity, nil
	}, nil)
	deps.startup = func(bool) error { t.Fatal("exit must not modify Windows startup"); return nil }
	deps.startupOn = true
	a, err := newAgent(defaultSource, deps, func() { exits.Add(1) })
	if err != nil {
		t.Fatal(err)
	}
	post := func(token, origin string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(http.MethodPost, "http://"+uiAddress+"/exit", strings.NewReader("{}"))
		r.Host = uiAddress
		r.Header.Set("Origin", origin)
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("X-CSRF-Token", token)
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		return w
	}
	if w := post("invalid", "http://"+uiAddress); w.Code != http.StatusForbidden {
		t.Fatalf("exit without CSRF must be rejected, status=%d", w.Code)
	}
	if exits.Load() != 0 {
		t.Fatal("unauthorized exit invoked callback")
	}
	if w := post(a.csrf, "http://"+uiAddress); w.Code != http.StatusOK || !strings.Contains(w.Body.String(), `"ok":true`) {
		t.Fatalf("authorized exit failed, status=%d body=%s", w.Code, w.Body.String())
	}
	if exits.Load() != 1 {
		t.Fatalf("exit callback called %d times", exits.Load())
	}
	if store.p == nil || !store.p.Resume || store.p.Token != p.Token {
		t.Fatal("exit modified saved pairing, resume setting or token")
	}
	if !a.snapshot().StartupEnabled || !a.snapshot().ResumeEnabled {
		t.Fatal("exit changed next-start settings")
	}
}
