package main

import (
	"context"
	"encoding/json"
	"net/url"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// Run only with the disposable loopback FastAPI fixture, never production.
func TestConnectEndToEnd(t *testing.T) {
	base := os.Getenv("SWIMTAB_E2E_API")
	if base == "" {
		t.Skip("run scripts/syncagent-integration.py")
	}
	u, err := url.Parse(base)
	if err != nil || u.Scheme != "http" || u.Hostname() != "127.0.0.1" || u.Port() == "" || u.User != nil || u.Path != "" || u.RawQuery != "" || u.Fragment != "" {
		t.Fatal("integration API must be loopback")
	}
	publication := os.Getenv("SWIMTAB_E2E_PUBLICATION")
	if !strings.HasPrefix(publication, "2026/SWIMTAB_TEST_") {
		t.Fatal("integration publication must be synthetic")
	}
	b, err := os.ReadFile(os.Getenv("SWIMTAB_E2E_FIXTURE"))
	if err != nil {
		t.Fatal(err)
	}
	var data map[string]json.RawMessage
	if json.Unmarshal(b, &data) != nil {
		t.Fatal("invalid fixture")
	}
	replies := make(map[string]string, len(data))
	for path, body := range data {
		replies[path] = string(body)
	}
	var changed atomic.Bool
	source, _ := fixtureServer(t, replies, func(path string, _ int, payload string) (int, string) {
		if changed.Load() && path == "/results/1" {
			payload = strings.ReplaceAll(payload, "30.03", "29.87")
		}
		return 200, payload
	})
	remote := newSender(base + "/api/athletes/live/sync")
	store := &fakePairStore{}
	a, err := newAgent(source.URL, agentDeps{inspect: Inspect, collect: Collect, match: MatchCatalog, store: store, interval: 50 * time.Millisecond, maxBackoff: 200 * time.Millisecond,
		catalog: func(ctx context.Context) ([]CatalogEntry, error) {
			id, e := Inspect(ctx, source.URL)
			return []CatalogEntry{{ID: publication, Title: id.Name, Year: 2026, SessionDates: id.Dates}}, e
		},
		preflight:      func(ctx context.Context, b string, id MeetIdentity) error { _, _, e := Collect(ctx, b, id); return e },
		previewConnect: remote.PreviewConnect, claimConnect: remote.ClaimConnect, send: remote.Send, heartbeat: remote.Heartbeat}, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		a.stop()
		waitFor(t, func() bool { a.mu.Lock(); defer a.mu.Unlock(); return !a.activeLocked() })
	}()
	if err = a.detect(context.Background(), source.URL); err != nil {
		t.Fatal(err)
	}
	if !a.snapshot().SourceReady {
		t.Fatal(a.snapshot().Message)
	}
	if err = a.previewConnection(context.Background(), os.Getenv("SWIMTAB_E2E_TICKET")); err != nil {
		t.Fatal(err)
	}
	if s := a.snapshot(); !s.PendingMatches || s.PendingReplace || s.Sent != 0 {
		t.Fatal("unexpected preview state")
	}
	if err = a.startFromUI(context.Background(), publication, "", false); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(10 * time.Second)
	for a.snapshot().Sent < 1 && time.Now().Before(deadline) {
		if a.snapshot().Phase == "failed" {
			t.Fatal(a.snapshot().Message)
		}
		time.Sleep(20 * time.Millisecond)
	}
	first := a.snapshot()
	if first.Sent != 1 || first.Revision == "" || !first.ResumeEnabled {
		t.Fatal("first snapshot not confirmed", first.Message)
	}
	changed.Store(true)
	deadline = time.Now().Add(10 * time.Second)
	for a.snapshot().Revision == first.Revision && time.Now().Before(deadline) {
		if a.snapshot().Phase == "failed" {
			t.Fatal(a.snapshot().Message)
		}
		time.Sleep(20 * time.Millisecond)
	}
	final := a.snapshot()
	if final.Sent < 2 || final.Revision == first.Revision || final.Phase != "running" {
		t.Fatal("second snapshot not confirmed", final.Message)
	}
	t.Log("two real backend confirmations; auto-save/resume armed; changed semantic snapshot published")
}
