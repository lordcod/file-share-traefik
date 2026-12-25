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

func TestConnectSenderWireAndSecretFreeFailure(t *testing.T) {
	ticket, token := strings.Repeat("t", 43), strings.Repeat("k", 43)
	var requests atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var b map[string]any
		if r.Method != "POST" || r.URL.RawQuery != "" || json.NewDecoder(r.Body).Decode(&b) != nil || b["ticket"] != ticket || b["current_token"] != token {
			t.Error("incorrect connection request")
		}
		n := requests.Add(1)
		if n == 1 {
			if r.URL.Path != "/api/athletes/live/connect/preview" || b["confirm_replace"] != nil {
				t.Error("incorrect preview")
			}
			_ = json.NewEncoder(w).Encode(connectReceipt{PublicationID: "2026/A/01", ExpectedName: "Test meet", LiveConnected: true, Reusable: true})
		} else if n == 2 {
			if r.URL.Path != "/api/athletes/live/connect/claim" || b["confirm_replace"] != true {
				t.Error("incorrect claim")
			}
			_ = json.NewEncoder(w).Encode(connectReceipt{PublicationID: "2026/A/01", ExpectedName: "Test meet", Token: token, Reused: true})
		} else {
			w.WriteHeader(410)
			_, _ = w.Write([]byte(ticket + token))
		}
	}))
	defer server.Close()
	remote := newSender(server.URL + "/api/athletes/live/sync")
	preview, err := remote.PreviewConnect(context.Background(), ticket, token)
	if err != nil || !preview.Reusable || preview.Token != "" {
		t.Fatal("preview failed", err)
	}
	claim, err := remote.ClaimConnect(context.Background(), ticket, token, true)
	if err != nil || !claim.Reused || claim.Token != token {
		t.Fatal("claim failed", err)
	}
	_, err = remote.PreviewConnect(context.Background(), ticket, token)
	if err == nil || strings.Contains(err.Error(), ticket) || strings.Contains(err.Error(), token) {
		t.Fatal("error leaked credentials or succeeded")
	}
}

func TestTicketPreviewThenExplicitStartAndRecovery(t *testing.T) {
	p := savedFixture()
	p.Resume = false
	store := &fakePairStore{p: &p}
	ticket := strings.Repeat("t", 43)
	var repaired atomic.Bool
	var previews, claims, sends atomic.Int32
	deps := pairedDeps(store, func(context.Context, string) (MeetIdentity, error) { return p.Identity, nil }, func(_ context.Context, id, token string, _ map[string]json.RawMessage) (sendReceipt, error) {
		if id != p.PublicationID || token != p.Token {
			t.Error("incorrect target or token")
		}
		sends.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	deps.preflight = func(context.Context, string, MeetIdentity) error {
		if !repaired.Load() {
			return &SourceHeatConflict{EventNumber: "68"}
		}
		return nil
	}
	deps.previewConnect = func(_ context.Context, grant, current string) (connectReceipt, error) {
		previews.Add(1)
		if grant != ticket || current != p.Token {
			t.Error("wrong preview request")
		}
		return connectReceipt{PublicationID: p.PublicationID, ExpectedName: p.Identity.Name, LiveConnected: true, Reusable: true}, nil
	}
	deps.claimConnect = func(_ context.Context, grant, current string, confirm bool) (connectReceipt, error) {
		claims.Add(1)
		if grant != ticket || current != p.Token || confirm {
			t.Error("existing key must be reused without forced replacement")
		}
		return connectReceipt{PublicationID: p.PublicationID, ExpectedName: p.Identity.Name, Token: p.Token, Reused: true}, nil
	}
	a, err := newAgent(defaultSource, deps, nil)
	if err != nil {
		t.Fatal(err)
	}
	if err = a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if s := a.snapshot(); s.Phase != "blocked" || !s.SourceVerified || s.SourceReady || !strings.Contains(s.Message, "68") {
		t.Fatal("wrong blocked state")
	}
	if err = a.previewConnection(context.Background(), ticket); err != nil {
		t.Fatal(err)
	}
	if err = a.startFromUI(context.Background(), p.PublicationID, "", false); err == nil {
		t.Fatal("conflicting data started")
	}
	if previews.Load() != 1 || claims.Load() != 0 || sends.Load() != 0 {
		t.Fatal("preview/blocked state sent or claimed")
	}
	encoded, _ := json.Marshal(a.snapshot())
	if strings.Contains(string(encoded), ticket) || strings.Contains(string(encoded), p.Token) {
		t.Fatal("state exposed credential")
	}
	repaired.Store(true)
	if err = a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if s := a.snapshot(); !s.PendingMatches || s.PendingReplace || !s.SourceReady || s.Selected != p.PublicationID {
		t.Fatal("saved reusable connection was not preserved")
	}
	if err = a.startFromUI(context.Background(), "2026/B/01", "", false); err == nil {
		t.Fatal("different target accepted")
	}
	if err = a.startFromUI(context.Background(), p.PublicationID, "", false); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "running" && a.snapshot().ResumeEnabled })
	if claims.Load() != 1 || sends.Load() != 1 || a.snapshot().PendingPublication != "" {
		t.Fatal("claim, first send or pending cleanup failed")
	}
	if err = a.stopExplicit(); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
	if store.p == nil || store.p.Resume {
		t.Fatal("explicit stop did not disarm saved connection")
	}
}

func TestTicketWrongSourceAndReplacementRequireExplicitConfirmation(t *testing.T) {
	p := savedFixture()
	var claims, sends atomic.Int32
	var actualName atomic.Value
	actualName.Store("Wrong meet")
	var changed atomic.Bool
	deps := pairedDeps(&fakePairStore{}, func(context.Context, string) (MeetIdentity, error) {
		v := p.Identity
		v.Name = actualName.Load().(string)
		return v, nil
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sends.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	deps.preflight = func(context.Context, string, MeetIdentity) error {
		if changed.Load() {
			return &SourceHeatConflict{EventNumber: "68"}
		}
		return nil
	}
	deps.previewConnect = func(context.Context, string, string) (connectReceipt, error) {
		return connectReceipt{PublicationID: p.PublicationID, ExpectedName: p.Identity.Name, LiveConnected: true}, nil
	}
	deps.claimConnect = func(_ context.Context, _, _ string, confirm bool) (connectReceipt, error) {
		claims.Add(1)
		if !confirm {
			t.Error("replacement without confirmation")
		}
		return connectReceipt{PublicationID: p.PublicationID, ExpectedName: p.Identity.Name, Token: p.Token}, nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.previewConnection(context.Background(), strings.Repeat("t", 43)); err != nil {
		t.Fatal(err)
	}
	if a.snapshot().PendingMatches {
		t.Fatal("wrong competition matched")
	}
	if err := a.startFromUI(context.Background(), p.PublicationID, "", true); err == nil {
		t.Fatal("wrong competition accepted")
	}
	actualName.Store(p.Identity.Name)
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.startFromUI(context.Background(), p.PublicationID, "", false); err == nil {
		t.Fatal("unconfirmed rotation accepted")
	}
	changed.Store(true)
	if err := a.startFromUI(context.Background(), p.PublicationID, "", true); err == nil {
		t.Fatal("source conflict after initial preflight accepted")
	}
	if claims.Load() != 0 || sends.Load() != 0 || a.snapshot().SourceReady {
		t.Fatal("unsafe claim on newly conflicting source")
	}
	changed.Store(false)
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.startFromUI(context.Background(), p.PublicationID, "", true); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return sends.Load() == 1 && a.snapshot().Phase == "running" })
	if claims.Load() != 1 {
		t.Fatal("wrong claim count")
	}
	a.stop()
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
}

func TestCrossSiteNavigationOnlyAllowsHTML(t *testing.T) {
	a := testAgent(t, nil, nil)
	for _, tc := range []struct {
		path, mode, dest string
		want             int
	}{{"/", "navigate", "document", 200}, {"/", "cors", "empty", 403}, {"/state", "navigate", "document", 403}, {"/health", "cors", "empty", 403}} {
		r := httptest.NewRequest("GET", "http://"+uiAddress+tc.path, nil)
		r.Header.Set("Sec-Fetch-Site", "cross-site")
		r.Header.Set("Sec-Fetch-Mode", tc.mode)
		r.Header.Set("Sec-Fetch-Dest", tc.dest)
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		if w.Code != tc.want {
			t.Fatalf("cross-site path %s got %d want %d", tc.path, w.Code, tc.want)
		}
	}
	if w := localPost(a, "/connect/preview", `{"Ticket":"`+strings.Repeat("t", 43)+`"}`, "https://panel.swimtab.ru", a.csrf, uiAddress); w.Code != 403 {
		t.Fatal("cross-origin preview allowed")
	}
}

func TestTicketPreviewWhileDiscoveryRuns(t *testing.T) {
	p := savedFixture()
	ready := make(chan struct{})
	entered := make(chan struct{})
	deps := pairedDeps(nil, func(ctx context.Context, _ string) (MeetIdentity, error) {
		close(entered)
		select {
		case <-ready:
			return p.Identity, nil
		case <-ctx.Done():
			return MeetIdentity{}, ctx.Err()
		}
	}, nil)
	deps.previewConnect = func(context.Context, string, string) (connectReceipt, error) {
		return connectReceipt{PublicationID: p.PublicationID, ExpectedName: p.Identity.Name}, nil
	}
	a, _ := newAgent(defaultSource, deps, nil)
	finished := make(chan error, 1)
	go func() { finished <- a.detect(context.Background(), defaultSource) }()
	select {
	case <-entered:
	case <-time.After(time.Second):
		t.Fatal("discovery did not start")
	}
	if err := a.previewConnection(context.Background(), strings.Repeat("t", 43)); err != nil {
		t.Fatal(err)
	}
	if a.snapshot().PendingMatches {
		t.Fatal("source matched before detection")
	}
	close(ready)
	select {
	case err := <-finished:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("discovery blocked")
	}
	if !a.snapshot().PendingMatches {
		t.Fatal("pending target was lost during discovery")
	}
	if err := a.cancelConnection(); err != nil || a.snapshot().PendingPublication != "" {
		t.Fatal("cancel failed", err)
	}
}

func TestConnectErrorClassification(t *testing.T) {
	var e *connectError
	if !errors.As(&connectError{status: 409}, &e) || !strings.Contains(e.Error(), "подтвердите") {
		t.Fatal("unexpected conflict message")
	}
}
