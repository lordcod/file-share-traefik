package main

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func watchFixture() MeetIdentity {
	return MeetIdentity{
		Name: "Test meet", City: "Test city", Number: "7",
		Dates: []string{"2026-12-25"}, Anchor: "original-session", Fingerprint: "original-hash",
	}
}

func watchCatalog(id, name string, dates ...string) []CatalogEntry {
	return []CatalogEntry{{ID: id, Title: name, Year: 2026, SessionDates: dates}}
}

func watchTestDeps(inspect func(context.Context, string) (MeetIdentity, error),
	catalog func(context.Context) ([]CatalogEntry, error)) agentDeps {
	return agentDeps{
		inspect:    inspect,
		catalog:    catalog,
		match:      MatchCatalog,
		preflight:  func(context.Context, string, MeetIdentity) error { return nil },
		interval:   20 * time.Millisecond,
		maxBackoff: 80 * time.Millisecond,
	}
}

func TestWatchContinuousUnavailableThenRecoversWithoutSending(t *testing.T) {
	var calls, sent atomic.Int32
	available := atomic.Bool{}
	id := watchFixture()
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) {
		calls.Add(1)
		if !available.Load() {
			return MeetIdentity{}, errors.New("Meet Manager is offline")
		}
		return id, nil
	}, func(context.Context) ([]CatalogEntry, error) {
		return watchCatalog("pub-A", id.Name, id.Dates...), nil
	})
	deps.send = func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sent.Add(1)
		return sendReceipt{}, nil
	}
	a, err := newAgent(defaultSource, deps, nil)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		WatchAgent(ctx, a, WatchOptions{Interval: 10 * time.Millisecond, Timeout: time.Second, AllowResume: true})
		close(done)
	}()
	waitFor(t, func() bool { return a.snapshot().Phase == "unavailable" && calls.Load() >= 2 })
	available.Store(true)
	waitFor(t, func() bool { return a.snapshot().Phase == "ready" })
	s := a.snapshot()
	if s.Selected != "pub-A" || !s.SourceVerified || !s.SourceReady || sent.Load() != 0 {
		t.Fatalf("unapproved publication must be discovered but never sent: %+v", s)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("watch did not stop after cancellation")
	}
}

func TestWatchDetectsNewCompetitionAfterMeetChange(t *testing.T) {
	old := watchFixture()
	current := MeetIdentity{Name: "Next competition", City: "Kazan", Number: "8", Dates: []string{"2026-12-27"}}
	saved := pairing{Source: defaultSource, Identity: old, PublicationID: "pub-A", Token: strings.Repeat("a", 43), Resume: true}
	store := &fakePairStore{p: &saved}
	var sent, inspections atomic.Int32
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) {
		inspections.Add(1)
		return current, nil
	}, func(context.Context) ([]CatalogEntry, error) {
		return watchCatalog("pub-B", current.Name, current.Dates...), nil
	})
	deps.store = store
	deps.send = func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sent.Add(1)
		return sendReceipt{}, nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	a.mu.Lock()
	a.state.Phase = "failed"
	a.state.SourceVerified = false
	a.state.ErrorCode = 0 // ErrMeetChanged, not a 401/409/422 server rejection
	a.mu.Unlock()
	watchStep(context.Background(), a, WatchOptions{AllowResume: true, Timeout: time.Second})
	s := a.snapshot()
	if s.Phase != "ready" || s.Meet == nil || s.Meet.Name != current.Name ||
		s.Selected != "pub-B" || !s.SourceVerified || sent.Load() != 0 || inspections.Load() == 0 {
		t.Fatalf("new competition must be visible but remain unauthorized: %+v", s)
	}
	if store.p == nil || !store.p.Resume || store.p.PublicationID != "pub-A" {
		t.Fatal("previously armed publication must stay bound only to old target")
	}
	if s.SavedUsable || s.PendingPublication != "" {
		t.Fatal("watch treated a new publication as previously authorized")
	}
}

func TestWatchReturnsToPreviouslyArmedPublicationWithoutAuthorizingNewMeet(t *testing.T) {
	approved := watchFixture()
	unapproved := MeetIdentity{Name: "Second meet", City: "Second city", Number: "2", Dates: []string{"2026-12-27"}}
	p := pairing{Source: defaultSource, Identity: approved, PublicationID: "approved-A", Token: strings.Repeat("q", 43), Resume: true}
	store := &fakePairStore{p: &p}
	var nowOnA atomic.Bool
	var sends atomic.Int32
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) {
		if nowOnA.Load() {
			return approved, nil
		}
		return unapproved, nil
	}, func(context.Context) ([]CatalogEntry, error) {
		return []CatalogEntry{
			{ID: "approved-A", Title: approved.Name, SessionDates: approved.Dates},
			{ID: "new-B", Title: unapproved.Name, SessionDates: unapproved.Dates},
		}, nil
	})
	deps.store = store
	deps.collect = func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error) {
		return map[string]json.RawMessage{"/globals": json.RawMessage(`{"name":"Test meet"}`)}, "hash", nil
	}
	deps.send = func(_ context.Context, id, key string, _ map[string]json.RawMessage) (sendReceipt, error) {
		if id != "approved-A" || key != p.Token || !nowOnA.Load() {
			t.Errorf("watch attempted publication with unauthorized ID/token or wrong meet")
			return sendReceipt{}, errors.New("unsafe send")
		}
		sends.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	a.mu.Lock()
	a.state.Phase = "failed"
	a.state.ErrorCode = 0
	a.state.SourceVerified = false
	a.mu.Unlock()
	watchStep(context.Background(), a, WatchOptions{AllowResume: true, Timeout: time.Second})
	if s := a.snapshot(); s.Phase != "ready" || s.Selected != "new-B" || s.SavedUsable || sends.Load() != 0 {
		t.Fatalf("unapproved B must only be discovered: %+v", s)
	}
	if store.p == nil || !store.p.Resume || store.p.PublicationID != "approved-A" {
		t.Fatal("previously armed A pairing should be kept separate while B is open")
	}
	nowOnA.Store(true)
	watchStep(context.Background(), a, WatchOptions{AllowResume: true, Timeout: time.Second})
	waitFor(t, func() bool { return sends.Load() >= 1 })
	if s := a.snapshot(); s.Selected != "approved-A" || s.Phase != "running" {
		t.Fatalf("returning to authorized A should resume A alone: %+v", s)
	}
	if err := a.stopExplicit(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { a.mu.Lock(); defer a.mu.Unlock(); return !a.activeLocked() })
	if store.p == nil || store.p.Resume {
		t.Fatal("explicit Stop must disarm even after successful authorized return")
	}
}

func TestWatchSkipsTerminalServerErrorsStopAndPendingTicket(t *testing.T) {
	var inspections atomic.Int32
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) {
		inspections.Add(1)
		return watchFixture(), nil
	}, func(context.Context) ([]CatalogEntry, error) {
		return watchCatalog("pub-A", "Test meet", "2026-12-25"), nil
	})
	a, _ := newAgent(defaultSource, deps, nil)
	for _, code := range []int{401, 409, 422, 503} {
		a.mu.Lock()
		a.state.Phase = "failed"
		a.state.ErrorCode = code
		a.state.SourceVerified = false
		a.mu.Unlock()
		watchStep(context.Background(), a, WatchOptions{})
	}
	a.mu.Lock()
	a.state.Phase = "stopped"
	a.state.ErrorCode = 0
	a.mu.Unlock()
	watchStep(context.Background(), a, WatchOptions{})
	a.mu.Lock()
	a.state.Phase = "idle"
	a.pendingTicket = "one-time-grant-not-to-be-consumed"
	a.mu.Unlock()
	watchStep(context.Background(), a, WatchOptions{})
	a.mu.Lock()
	a.pendingTicket = ""
	a.state.Phase = "running"
	a.cancel = func() {}
	a.mu.Unlock()
	watchStep(context.Background(), a, WatchOptions{})
	if inspections.Load() != 0 {
		t.Fatalf("watch must not override explicit Stop, ticket, active run or server failure: %d inspections", inspections.Load())
	}
}

func TestWatchRefreshesReadyOnlyWhenMeetMetadataChanges(t *testing.T) {
	old := watchFixture()
	newID := old
	newID.Anchor = "new-session-id"
	newID.Fingerprint = "new-fingerprint"
	newID.Dates = []string{"2026-12-24", "2026-12-25"}
	var changed atomic.Bool
	var inspections, catalogs atomic.Int32
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) {
		inspections.Add(1)
		if changed.Load() {
			return newID, nil
		}
		return old, nil
	}, func(context.Context) ([]CatalogEntry, error) {
		catalogs.Add(1)
		return watchCatalog("pub-A", old.Name, old.Dates...), nil
	})
	a, _ := newAgent(defaultSource, deps, nil)
	watchStep(context.Background(), a, WatchOptions{Timeout: time.Second})
	if catalogs.Load() != 1 || a.snapshot().Phase != "ready" {
		t.Fatal("initial discovery did not populate state")
	}
	watchStep(context.Background(), a, WatchOptions{Timeout: time.Second})
	if catalogs.Load() != 1 {
		t.Fatal("unchanged idle programme should not refetch entire catalog")
	}
	changed.Store(true)
	watchStep(context.Background(), a, WatchOptions{Timeout: time.Second})
	if catalogs.Load() != 2 || a.snapshot().Meet == nil || len(a.snapshot().Meet.Dates) != 2 {
		t.Fatal("changed programme should refresh discovery without treating same meet as new")
	}
	if inspections.Load() < 4 { // 1 initial + 1 unchanged + 1 check + 1 detect
		t.Fatal("periodic ready-state check did not run")
	}
}

func TestWatchNeverUsesSavedTokenForDifferentPublication(t *testing.T) {
	id := watchFixture()
	p := pairing{Source: defaultSource, Identity: id, PublicationID: "approved-A", Token: strings.Repeat("x", 43), Resume: true}
	store := &fakePairStore{p: &p}
	var sent atomic.Int32
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) { return id, nil },
		func(context.Context) ([]CatalogEntry, error) {
			return watchCatalog("unpaired-B", id.Name, id.Dates...), nil
		})
	deps.store = store
	deps.send = func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sent.Add(1)
		return sendReceipt{}, nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	watchStep(context.Background(), a, WatchOptions{AllowResume: true, Timeout: time.Second})
	s := a.snapshot()
	if s.Phase != "ready" || s.Selected != "unpaired-B" || !s.SavedUsable || !s.ResumeEnabled {
		t.Fatalf("saved approval state unexpected: %+v", s)
	}
	if sent.Load() != 0 || a.activeLocked() || !store.p.Resume {
		t.Fatal("watch reused approved-A token to start a different publication")
	}
}

func TestWatchNeverAutoResumesAmbiguousCatalogMatch(t *testing.T) {
	id := watchFixture()
	p := pairing{Source: defaultSource, Identity: id, PublicationID: "approved-A", Token: strings.Repeat("x", 43), Resume: true}
	store := &fakePairStore{p: &p}
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) { return id, nil },
		func(context.Context) ([]CatalogEntry, error) {
			return []CatalogEntry{
				{ID: "approved-A", Title: id.Name, SessionDates: id.Dates},
				{ID: "other-similar-meet", Title: id.Name, SessionDates: id.Dates},
			}, nil
		})
	deps.store = store
	deps.send = func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		t.Fatal("ambiguous catalog must not auto-send")
		return sendReceipt{}, nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	watchStep(context.Background(), a, WatchOptions{AllowResume: true, Timeout: time.Second})
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.activeLocked() || a.state.Phase != "ready" || len(a.state.Matches) != 2 ||
		!a.state.SavedUsable || !a.state.ResumeEnabled {
		t.Fatalf("ambiguous catalog must require explicit review: %+v", a.state)
	}
}

func TestWatchResumeRequiresPreviouslyArmedVerifiedExactPublication(t *testing.T) {
	id := watchFixture()
	var inspections, collected, sent atomic.Int32
	construct := func(armed, allowed bool) (*agent, *fakePairStore) {
		p := pairing{Source: defaultSource, Identity: id, PublicationID: "approved-A", Token: strings.Repeat("x", 43), Resume: armed}
		store := &fakePairStore{p: &p}
		deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) {
			inspections.Add(1)
			return id, nil
		}, func(context.Context) ([]CatalogEntry, error) {
			return watchCatalog("approved-A", id.Name, id.Dates...), nil
		})
		deps.store = store
		deps.collect = func(ctx context.Context, _ string, _ MeetIdentity) (map[string]json.RawMessage, string, error) {
			collected.Add(1)
			<-ctx.Done() // test: permit verification but never simulate a send
			return nil, "", ctx.Err()
		}
		deps.send = func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
			sent.Add(1)
			return sendReceipt{}, errors.New("no actual send permitted")
		}
		a, _ := newAgent(defaultSource, deps, nil)
		watchStep(context.Background(), a, WatchOptions{AllowResume: allowed, Timeout: time.Second})
		return a, store
	}
	unarmed, _ := construct(false, true)
	if unarmed.activeLocked() || unarmed.snapshot().Phase != "ready" {
		t.Fatal("unarmed saved pairing was automatically restarted")
	}
	disabled, _ := construct(true, false)
	if disabled.activeLocked() || disabled.snapshot().Phase != "ready" {
		t.Fatal("explicit ticket launch must disable auto resume")
	}
	armed, store := construct(true, true)
	armed.mu.Lock()
	active := armed.activeLocked()
	phase := armed.state.Phase
	armed.mu.Unlock()
	if !active || phase != "starting" {
		t.Fatal("previously armed, verified saved publication was not eligible for resume")
	}
	waitFor(t, func() bool { return collected.Load() > 0 })
	if sent.Load() != 0 {
		t.Fatal("watch sent data before full Collect/verification")
	}
	if err := armed.stopExplicit(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { armed.mu.Lock(); defer armed.mu.Unlock(); return !armed.activeLocked() })
	if store.p == nil || store.p.Resume {
		t.Fatal("explicit Stop must disarm saved authorization")
	}
	watchStep(context.Background(), armed, WatchOptions{AllowResume: true, Timeout: time.Second})
	armed.mu.Lock()
	defer armed.mu.Unlock()
	if armed.activeLocked() || sent.Load() != 0 {
		t.Fatal("watch restarted explicitly stopped publication")
	}
}

func TestWatchPreflightBlockedRecoversWithoutAutoPublication(t *testing.T) {
	id := watchFixture()
	var blocked atomic.Bool
	blocked.Store(true)
	deps := watchTestDeps(func(context.Context, string) (MeetIdentity, error) { return id, nil },
		func(context.Context) ([]CatalogEntry, error) {
			return watchCatalog("pub-new", id.Name, id.Dates...), nil
		})
	deps.preflight = func(context.Context, string, MeetIdentity) error {
		if blocked.Load() {
			return ErrIncomplete
		}
		return nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	watchStep(context.Background(), a, WatchOptions{AllowResume: true})
	if s := a.snapshot(); s.Phase != "blocked" || s.SourceReady {
		t.Fatalf("expected incomplete read-only discovery: %+v", s)
	}
	blocked.Store(false)
	watchStep(context.Background(), a, WatchOptions{AllowResume: true})
	if s := a.snapshot(); s.Phase != "ready" || !s.SourceReady || !s.SourceVerified {
		t.Fatalf("repaired source should recover without operator refreshing manually: %+v", s)
	}
}
