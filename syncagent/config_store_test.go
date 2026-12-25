package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestHeartbeatSender(t *testing.T) {
	p := savedFixture()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.URL.Path != "/api/athletes/live/heartbeat" || r.URL.RawQuery != "" || r.Header.Get("Authorization") != "Bearer "+p.Token {
			t.Error("wrong heartbeat request")
		}
		var payload map[string]string
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil || len(payload) != 1 || payload["publication_id"] != p.PublicationID {
			t.Error("wrong heartbeat body")
		}
		_, _ = w.Write([]byte("{\"published\":false,\"revision\":\"\",\"changed\":false}"))
	}))
	defer srv.Close()
	receipt, err := newSender(srv.URL+"/api/athletes/live/sync").Heartbeat(context.Background(), p.PublicationID, p.Token)
	if err != nil || receipt.Published {
		t.Fatal("heartbeat must allow missing publication", err)
	}
}

func savedFixture() pairing {
	return pairing{Source: defaultSource, PublicationID: "2026/A/01", Token: strings.Repeat("x", 43), Resume: true, Identity: MeetIdentity{Name: "Test meet", City: "Test city", Anchor: "session-1", Fingerprint: "stable-fingerprint", Dates: []string{"2026-12-25"}}}
}

type fakePairStore struct{ p *pairing }

func (s *fakePairStore) Load() (*pairing, error) {
	if s.p == nil {
		return nil, nil
	}
	p := *s.p
	return &p, nil
}
func (s *fakePairStore) Save(p pairing) error { s.p = &p; return nil }
func (s *fakePairStore) Clear() error         { s.p = nil; return nil }
func pairedDeps(store pairingStore, inspect func(context.Context, string) (MeetIdentity, error), send func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error)) agentDeps {
	return agentDeps{store: store, inspect: inspect, catalog: func(context.Context) ([]CatalogEntry, error) {
		return []CatalogEntry{{ID: "2026/A/01", Title: "Test meet"}}, nil
	},
		match: func(_ MeetIdentity, e []CatalogEntry) []CatalogEntry { return e },
		collect: func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error) {
			return nil, "hash", nil
		},
		send: send, interval: 5 * time.Millisecond, maxBackoff: 20 * time.Millisecond, heartbeatInterval: 12 * time.Millisecond}
}
func TestSavedPairingRequiresExplicitStartAndStopDisarms(t *testing.T) {
	p := savedFixture()
	store := &fakePairStore{}
	var sent atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) { return p.Identity, nil }, func(_ context.Context, id, token string, _ map[string]json.RawMessage) (sendReceipt, error) {
		if id != p.PublicationID || token != p.Token {
			t.Error("wrong pairing")
		}
		sent.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	a, err := newAgent(defaultSource, deps, nil)
	if err != nil {
		t.Fatal(err)
	}
	a.resumeSaved()
	if err = a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if sent.Load() != 0 || store.p != nil {
		t.Fatal("unintended start/save")
	}
	if err = a.startWithOptions(p.PublicationID, p.Token, true, true); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().ResumeEnabled })
	encoded, _ := json.Marshal(a.snapshot())
	if strings.Contains(string(encoded), p.Token) {
		t.Fatal("token in state")
	}
	if err = a.stopExplicit(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
	if store.p == nil || store.p.Resume {
		t.Fatal("stop did not persist disarm")
	}
	b, _ := newAgent(defaultSource, deps, nil)
	b.resumeSaved()
	time.Sleep(20 * time.Millisecond)
	if sent.Load() != 1 || b.snapshot().Phase != "idle" {
		t.Fatal("resumed after Stop")
	}
	if err = b.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if !b.snapshot().SavedUsable || b.snapshot().Selected != p.PublicationID {
		t.Fatal("saved pairing not selected")
	}
	if err = b.startWithOptions(p.PublicationID, "", true, true); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return b.snapshot().ResumeEnabled })
	b.stop()
	waitFor(t, func() bool { return b.snapshot().Phase == "stopped" })
}
func TestResumeRetriesAndRejectsChangedIdentity(t *testing.T) {
	p := savedFixture()
	store := &fakePairStore{p: &p}
	var attempts, sends atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) {
		if attempts.Add(1) == 1 {
			return MeetIdentity{}, errors.New("offline")
		}
		actual := p.Identity
		actual.Dates = []string{"2026-12-27"}
		return actual, nil
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sends.Add(1)
		return sendReceipt{}, nil
	})
	a, _ := newAgent(defaultSource, deps, nil)
	a.resumeSaved()
	waitFor(t, func() bool {
		s := a.snapshot()
		return s.Phase == "failed" && s.ResumeEnabled && !s.SourceVerified
	})
	if attempts.Load() < 2 || sends.Load() != 0 || !store.p.Resume || store.p.PublicationID != p.PublicationID {
		t.Fatal("meet switch must stop sends but retain the originally armed publication only")
	}
}

func TestSavedLegacyPairingIgnoresOldAnchorAndFingerprint(t *testing.T) {
	previous := savedFixture() // Format persisted by older releases.
	if !previous.valid() {
		t.Fatal("existing saved connection became invalid")
	}
	actual := previous.Identity
	actual.Anchor = "new-session-identifier"
	actual.Fingerprint = "new-fingerprint"
	actual.Dates = []string{"2026-12-24", "2026-12-25", "2026-12-26"}
	if !identityEqual(previous.Identity, actual) || !expectedMatches(previous.Identity, actual) {
		t.Fatal("legacy pairing must follow general meet identity, not internal session markers")
	}
	store := &fakePairStore{p: &previous}
	loaded, err := store.Load()
	if err != nil || loaded == nil || !loaded.valid() || !identityEqual(loaded.Identity, actual) {
		t.Fatalf("legacy pairing no longer reusable: %v", err)
	}
	newPair := previous
	newPair.Identity.Anchor = ""
	newPair.Identity.Fingerprint = ""
	if !newPair.valid() {
		t.Fatal("new pairing should not require deprecated session anchor/hash")
	}
	newPair.Identity.Dates = nil
	if newPair.valid() {
		t.Fatal("saved pairing without dates must not enable an unverified resume")
	}
}

func TestConfigStoreLoadsLegacySavedJSONAndAnchorlessPairing(t *testing.T) {
	const prefix = "test-sealed:"
	protect := func(plain []byte) ([]byte, error) {
		return append([]byte(prefix), plain...), nil
	}
	unprotect := func(sealed []byte) ([]byte, error) {
		if !bytes.HasPrefix(sealed, []byte(prefix)) {
			return nil, errors.New("not sealed")
		}
		return append([]byte(nil), sealed[len(prefix):]...), nil
	}
	store := configStore{path: filepath.Join(t.TempDir(), "legacy-pairing.bin"), protect: protect, unprotect: unprotect}
	legacy := savedFixture()
	legacyJSON, err := json.Marshal(legacy)
	if err != nil {
		t.Fatal(err)
	}
	// Simulates encrypted bytes from an older release without writing to
	// the user's real DPAPI store or touching the registry.
	sealed, _ := protect(legacyJSON)
	if err := os.WriteFile(store.path, sealed, 0600); err != nil {
		t.Fatal(err)
	}
	loaded, err := store.Load()
	if err != nil || loaded == nil || loaded.Identity.Anchor != legacy.Identity.Anchor ||
		loaded.Identity.Fingerprint != legacy.Identity.Fingerprint || loaded.Token != legacy.Token {
		t.Fatalf("legacy config failed to load unchanged: %v", err)
	}
	current := legacy
	current.Identity.Anchor = ""
	current.Identity.Fingerprint = ""
	current.Identity.Dates = []string{"2026-12-25", "2026-12-26"}
	modern := configStore{path: filepath.Join(t.TempDir(), "current-pairing.bin"), protect: protect, unprotect: unprotect}
	if err := modern.Save(current); err != nil {
		t.Fatalf("anchorless configuration must save: %v", err)
	}
	updated, err := modern.Load()
	if err != nil || updated == nil || !identityEqual(updated.Identity, current.Identity) ||
		updated.Identity.Anchor != "" || updated.Identity.Fingerprint != "" {
		t.Fatalf("new general-identity config failed roundtrip: %v", err)
	}
}
func TestResumeSameIdentityAndHeartbeatRevocation(t *testing.T) {
	p := savedFixture()
	store := &fakePairStore{p: &p}
	var sent, beats, inspected atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) { inspected.Add(1); return p.Identity, nil }, func(_ context.Context, id, token string, _ map[string]json.RawMessage) (sendReceipt, error) {
		if inspected.Load() == 0 || id != p.PublicationID || token != p.Token {
			t.Error("resume without validation")
		}
		sent.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	deps.heartbeat = func(context.Context, string, string) (sendReceipt, error) {
		if beats.Add(1) == 1 {
			return sendReceipt{Published: true, Revision: "different"}, nil
		}
		return sendReceipt{}, &sendError{code: 401, message: "revoked"}
	}
	a, _ := newAgent(defaultSource, deps, nil)
	a.resumeSaved()
	waitFor(t, func() bool { return a.snapshot().Phase == "failed" && a.snapshot().SavedPublication == "" })
	if s := a.snapshot(); s.ErrorCode != 401 || s.LastSuccess == "" || s.LastContact == "" || s.ResumeEnabled {
		t.Fatalf("revoked key state: %+v", s)
	}
	if sent.Load() != 2 || beats.Load() != 2 || store.p != nil {
		t.Fatalf("expected full refresh then revoke: sent=%d beats=%d", sent.Load(), beats.Load())
	}
}
func TestStopBeforeResumeVerification(t *testing.T) {
	p := savedFixture()
	store := &fakePairStore{p: &p}
	var attempted atomic.Bool
	deps := pairedDeps(store, func(ctx context.Context, _ string) (MeetIdentity, error) {
		attempted.Store(true)
		<-ctx.Done()
		return MeetIdentity{}, ctx.Err()
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		t.Error("unexpected send")
		return sendReceipt{}, nil
	})
	a, _ := newAgent(defaultSource, deps, nil)
	a.resumeSaved()
	waitFor(t, attempted.Load)
	a.stop()
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
	if a.snapshot().Meet != nil || len(a.snapshot().Catalog) != 0 || store.p.Resume {
		t.Fatal("stale verified pairing or armed resume")
	}
}
func TestStartupRequiresExplicitAction(t *testing.T) {
	p := savedFixture()
	calls := 0
	deps := pairedDeps(nil, func(context.Context, string) (MeetIdentity, error) { return p.Identity, nil }, nil)
	deps.startup = func(enabled bool) error { calls++; return nil }
	a, _ := newAgent(defaultSource, deps, nil)
	a.resumeSaved()
	if calls != 0 || a.snapshot().StartupEnabled {
		t.Fatal("startup enabled automatically")
	}
	origin := "http://" + uiAddress
	if w := localPost(a, "/startup", "{\"Enabled\":true}", origin, a.csrf, uiAddress); w.Code != 200 || calls != 1 || !a.snapshot().StartupEnabled {
		t.Fatal("explicit startup failed")
	}
	if w := localPost(a, "/startup", "{\"Enabled\":false}", origin, a.csrf, uiAddress); w.Code != 200 || calls != 2 || a.snapshot().StartupEnabled {
		t.Fatal("explicit disable failed")
	}
}
