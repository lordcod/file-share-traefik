package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type fakeGlobalStore struct {
	g    *globalCredential
	fail bool
}

func (s *fakeGlobalStore) Load() (*globalCredential, error) {
	if s.g == nil {
		return nil, nil
	}
	g := *s.g
	return &g, nil
}
func (s *fakeGlobalStore) Save(g globalCredential) error {
	if s.fail {
		return errors.New("write failure")
	}
	s.g = &g
	return nil
}
func (s *fakeGlobalStore) Clear() error {
	if s.fail {
		return errors.New("clear failure")
	}
	s.g = nil
	return nil
}

func TestGlobalKeySettingsPreserveLegacyOnFailure(t *testing.T) {
	p := savedFixture()
	store := &fakePairStore{p: &p}
	g := &fakeGlobalStore{}
	var checks atomic.Int32
	deps := agentDeps{store: store, globalStore: g, checkGlobalKey: func(_ context.Context, token string) error {
		checks.Add(1)
		if token == strings.Repeat("b", 43) {
			return errors.New("not global")
		}
		return nil
	}}
	a, err := newAgent(defaultSource, deps, nil)
	if err != nil {
		t.Fatal(err)
	}
	if a.snapshot().GlobalKeyConfigured {
		t.Fatal("legacy key must not become global")
	}
	key := strings.Repeat("a", 43)
	if err = a.setGlobalKey(context.Background(), key); err != nil {
		t.Fatal(err)
	}
	id := g.g.ID
	if !a.snapshot().GlobalKeyConfigured || checks.Load() != 1 || g.g.Token != key {
		t.Fatal("validated key not stored")
	}
	if err = a.setGlobalKey(context.Background(), strings.Repeat("b", 43)); err == nil {
		t.Fatal("invalid global key accepted")
	}
	g.fail = true
	if err = a.setGlobalKey(context.Background(), strings.Repeat("c", 43)); err == nil {
		t.Fatal("failed save accepted")
	}
	if err = a.setGlobalKey(context.Background(), ""); err == nil {
		t.Fatal("failed clear accepted")
	}
	if g.g.ID != id || a.global.ID != id || store.p.Token != p.Token || !store.p.Resume {
		t.Fatal("failed change modified previous credentials")
	}
	state, _ := json.Marshal(a.snapshot())
	if strings.Contains(string(state), key) || strings.Contains(string(state), id) || strings.Contains(string(state), p.Token) {
		t.Fatal("credential leaked in state")
	}
	g.fail = false
	if err = a.setGlobalKey(context.Background(), ""); err != nil {
		t.Fatal(err)
	}
	if g.g != nil || a.snapshot().GlobalKeyConfigured || store.p.Token != p.Token || !store.p.Resume {
		t.Fatal("clear must not affect legacy pairing")
	}
}

func TestGlobalKeyUniqueStartExplicitResumeAndStop(t *testing.T) {
	p := savedFixture()
	key := strings.Repeat("g", 43)
	g := &fakeGlobalStore{g: &globalCredential{Token: key, ID: strings.Repeat("a", 64)}}
	store := &fakePairStore{}
	var sends atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) { return p.Identity, nil },
		func(_ context.Context, id, token string, _ map[string]json.RawMessage) (sendReceipt, error) {
			if id != p.PublicationID || token != key {
				t.Error("wrong global target or key")
			}
			sends.Add(1)
			return sendReceipt{Published: true, Revision: "r1"}, nil
		})
	deps.globalStore = g
	deps.checkGlobalKey = func(context.Context, string) error { return nil }
	catalog := []CatalogEntry{{ID: p.PublicationID, Title: p.Identity.Name, SessionDates: p.Identity.Dates}}
	deps.catalog = func(context.Context) ([]CatalogEntry, error) { return catalog, nil }
	deps.match = MatchCatalog
	a, _ := newAgent(defaultSource, deps, nil)
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	a.resumeSaved()
	if sends.Load() != 0 {
		t.Fatal("configured key alone must not start")
	}
	catalog = append(catalog, CatalogEntry{ID: "other", Title: p.Identity.Name, SessionDates: p.Identity.Dates})
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.startFromUIWithResume(context.Background(), p.PublicationID, "", false, true); err == nil {
		t.Fatal("ambiguous global target accepted")
	}
	catalog = catalog[:1]
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.startFromUIWithResume(context.Background(), p.PublicationID, "", false, true); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().ResumeEnabled })
	if err := a.setGlobalKey(context.Background(), strings.Repeat("c", 43)); err == nil {
		t.Fatal("active key change accepted")
	}
	if err := a.stopExplicit(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
	if store.p == nil || store.p.Token != "" || store.p.GlobalID != g.g.ID || store.p.Resume {
		t.Fatal("global binding must reference key without storing key and Stop must disarm")
	}
	b, _ := newAgent(defaultSource, deps, nil)
	b.resumeSaved()
	if err := b.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	watchResumeIfArmed(context.Background(), b, WatchOptions{AllowResume: true})
	time.Sleep(20 * time.Millisecond)
	if sends.Load() != 1 {
		t.Fatal("resumed after Stop")
	}
	if err := b.startFromUIWithResume(context.Background(), p.PublicationID, "", false, false); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return b.snapshot().Sent == 1 })
	if b.snapshot().ResumeEnabled {
		t.Fatal("resume without consent")
	}
	b.shutdown()
	waitFor(t, func() bool { return b.snapshot().Phase == "stopped" })
}

func TestGlobalKeyRotationInvalidatesArmedBinding(t *testing.T) {
	p := savedFixture()
	p.Token = ""
	p.GlobalID = strings.Repeat("a", 64)
	g := &fakeGlobalStore{g: &globalCredential{Token: strings.Repeat("g", 43), ID: p.GlobalID}}
	store := &fakePairStore{p: &p}
	a, _ := newAgent(defaultSource, agentDeps{store: store, globalStore: g, checkGlobalKey: func(context.Context, string) error { return nil }}, nil)
	if !a.snapshot().ResumeEnabled {
		t.Fatal("expected saved consent")
	}
	if err := a.setGlobalKey(context.Background(), strings.Repeat("h", 43)); err != nil {
		t.Fatal(err)
	}
	if a.snapshot().ResumeEnabled || a.snapshot().SavedUsable || g.g.ID == p.GlobalID {
		t.Fatal("rotation must invalidate previous consent")
	}
	a.resumeSaved()
	if a.snapshot().Phase != "idle" {
		t.Fatal("rotation started old binding")
	}
}

func TestGlobalKeyResumeSwitchesOnlyUniqueNewMeet(t *testing.T) {
	p := savedFixture()
	p.Token = ""
	p.GlobalID = strings.Repeat("a", 64)
	g := &fakeGlobalStore{g: &globalCredential{Token: strings.Repeat("g", 43), ID: p.GlobalID}}
	store := &fakePairStore{p: &p}
	newMeet := p.Identity
	newMeet.Name = "Next meet"
	newMeet.Dates = []string{"2026-12-27"}
	newMeet.Fingerprint = "new-meet"
	const nextID = "2026/A/02"
	var sent atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) { return newMeet, nil },
		func(_ context.Context, id, key string, _ map[string]json.RawMessage) (sendReceipt, error) {
			if id != nextID || key != g.g.Token {
				t.Error("global auto-resume used wrong target")
			}
			sent.Add(1)
			return sendReceipt{Published: true, Revision: "r1"}, nil
		})
	deps.globalStore = g
	deps.checkGlobalKey = func(context.Context, string) error { return nil }
	catalog := []CatalogEntry{
		{ID: nextID, Title: newMeet.Name, SessionDates: newMeet.Dates},
		{ID: "duplicate", Title: newMeet.Name, SessionDates: newMeet.Dates},
	}
	deps.catalog = func(context.Context) ([]CatalogEntry, error) { return catalog, nil }
	deps.match = MatchCatalog
	a, _ := newAgent(defaultSource, deps, nil)
	a.resumeSaved()
	if a.snapshot().Phase != "idle" {
		t.Fatal("global resume must wait for catalog")
	}
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	watchResumeIfArmed(context.Background(), a, WatchOptions{AllowResume: true})
	if sent.Load() != 0 || !a.snapshot().ResumeEnabled {
		t.Fatal("ambiguous match must wait without losing consent")
	}
	catalog = catalog[:1]
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	watchResumeIfArmed(context.Background(), a, WatchOptions{AllowResume: false})
	if sent.Load() != 0 {
		t.Fatal("ticket launch must not resume")
	}
	watchResumeIfArmed(context.Background(), a, WatchOptions{AllowResume: true})
	waitFor(t, func() bool { return a.snapshot().ResumeEnabled && a.snapshot().SavedPublication == nextID })
	if err := a.stopExplicit(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
	if sent.Load() != 1 || store.p.Resume || store.p.GlobalID != g.g.ID || store.p.Token != "" {
		t.Fatal("auto-switch must preserve global binding and Stop disarms")
	}
}

func TestGlobalKeyLocalEndpointRequiresExplicitTokenAndCSRF(t *testing.T) {
	store := &fakeGlobalStore{}
	a, _ := newAgent(defaultSource, agentDeps{globalStore: store, checkGlobalKey: func(context.Context, string) error { return nil }}, nil)
	request := func(body string, csrf bool) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "http://"+uiAddress+"/system/key", strings.NewReader(body))
		req.Header.Set("Origin", "http://"+uiAddress)
		req.Header.Set("Content-Type", "application/json")
		if csrf {
			req.Header.Set("X-CSRF-Token", a.csrf)
		}
		w := httptest.NewRecorder()
		a.ServeHTTP(w, req)
		return w
	}
	key := strings.Repeat("k", 43)
	if w := request(`{"Token":"`+key+`"}`, false); w.Code != 403 {
		t.Fatal("CSRF bypass")
	}
	if w := request(`{"Token":"`+key+`"}`, true); w.Code != 200 || strings.Contains(w.Body.String(), key) {
		t.Fatal("key save failed or leaked")
	}
	if w := request(`{}`, true); w.Code != 400 || store.g == nil {
		t.Fatal("missing token cleared key")
	}
	if w := request(`{"Token":""}`, true); w.Code != 200 || store.g != nil {
		t.Fatal("explicit clear failed")
	}
}
