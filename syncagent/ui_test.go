package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestSender(t *testing.T) {
	const token = "test-token"
	const id = "2026/ABC/01"
	var code atomic.Int32
	code.Store(200)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.URL.RawQuery != "" || r.Header.Get("Authorization") != "Bearer "+token {
			t.Error("incorrect request")
		}
		var body struct {
			PublicationID string
			Resources     map[string]json.RawMessage
		}
		var raw struct {
			PublicationID string
			Resources     map[string]json.RawMessage
		}
		// The production body uses snake_case.
		var wire map[string]json.RawMessage
		if err := json.NewDecoder(r.Body).Decode(&wire); err != nil {
			t.Error(err)
		}
		_ = json.Unmarshal(wire["publication_id"], &raw.PublicationID)
		_ = json.Unmarshal(wire["resources"], &raw.Resources)
		body = raw
		if body.PublicationID != id || string(body.Resources["/globals"]) != "{\"name\":\"Meet\"}" {
			t.Error("wrong body")
		}
		w.WriteHeader(int(code.Load()))
		_, _ = fmt.Fprint(w, "{\"published\":true,\"revision\":\"rev1\",\"changed\":true}")
	}))
	defer srv.Close()
	s := newSender(srv.URL)
	res := map[string]json.RawMessage{"/globals": json.RawMessage("{\"name\":\"Meet\"}")}
	receipt, err := s.Send(context.Background(), id, token, res)
	if err != nil || receipt.Revision != "rev1" {
		t.Fatalf("send: %v %v", receipt, err)
	}
	for _, test := range []struct {
		code  int
		retry bool
	}{{401, false}, {409, false}, {422, false}, {429, true}, {503, true}} {
		code.Store(int32(test.code))
		_, err = s.Send(context.Background(), id, token, res)
		var failure *sendError
		if !errors.As(err, &failure) || failure.retry != test.retry || failure.code != test.code {
			t.Fatalf("status %d: %v", test.code, err)
		}
	}
}

func TestSenderDoesNotFollowRedirect(t *testing.T) {
	var followed atomic.Bool
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { followed.Store(true) }))
	defer target.Close()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL, http.StatusTemporaryRedirect)
	}))
	defer srv.Close()
	_, err := newSender(srv.URL).Send(context.Background(), "2026/A/01", "test", nil)
	if err == nil || followed.Load() {
		t.Fatal("sender followed redirect")
	}
}

func testAgent(t *testing.T, collect func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error), send func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error)) *agent {
	t.Helper()
	catalog := []CatalogEntry{{ID: "2026/A/01", Title: "Test meet"}, {ID: "2026/B/01", Title: "Another meet"}}
	agent, err := newAgent(defaultSource, agentDeps{
		inspect: func(context.Context, string) (MeetIdentity, error) {
			return MeetIdentity{Name: "Test meet", City: "Test city", Dates: []string{"2026-12-25"}}, nil
		},
		catalog: func(context.Context) ([]CatalogEntry, error) { return catalog, nil },
		match:   func(MeetIdentity, []CatalogEntry) []CatalogEntry { return catalog[:1] },
		collect: collect, send: send, interval: 10 * time.Millisecond, maxBackoff: 40 * time.Millisecond,
	}, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		agent.stop()
		waitFor(t, func() bool { agent.mu.Lock(); defer agent.mu.Unlock(); return !agent.activeLocked() })
	})
	return agent
}

func waitFor(t *testing.T, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for !condition() {
		if time.Now().After(deadline) {
			t.Fatal("timed out")
		}
		time.Sleep(time.Millisecond)
	}
}

func localPost(a *agent, path, body, origin, csrf, host string) *httptest.ResponseRecorder {
	r := httptest.NewRequest("POST", "http://"+uiAddress+path, strings.NewReader(body))
	r.Host = host
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Origin", origin)
	r.Header.Set("X-CSRF-Token", csrf)
	w := httptest.NewRecorder()
	a.ServeHTTP(w, r)
	return w
}

func TestAgentExplicitStartFixedTargetAndMeetChange(t *testing.T) {
	var sent, collected atomic.Int32
	var changed atomic.Bool
	secret := strings.Repeat("x", 43)
	a := testAgent(t, func(ctx context.Context, base string, expected MeetIdentity) (map[string]json.RawMessage, string, error) {
		collected.Add(1)
		if expected.Name != "Test meet" || base != defaultSource {
			t.Error("wrong source identity")
		}
		if changed.Load() {
			return nil, "", ErrMeetChanged
		}
		return map[string]json.RawMessage{}, "same-hash", nil
	}, func(ctx context.Context, id, token string, resources map[string]json.RawMessage) (sendReceipt, error) {
		if id != "2026/B/01" || token != secret {
			t.Error("wrong fixed target")
		}
		sent.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	origin := "http://" + uiAddress
	startBody := "{\"PublicationID\":\"2026/B/01\",\"Token\":\"" + secret + "\"}"
	if w := localPost(a, "/start", startBody, origin, a.csrf, uiAddress); w.Code != 400 {
		t.Fatal("start without detection")
	}
	if w := localPost(a, "/detect", "{\"Source\":\""+defaultSource+"\"}", origin, a.csrf, uiAddress); w.Code != 200 {
		t.Fatal(w.Body.String())
	}
	if s := a.snapshot(); s.Selected != "2026/A/01" || s.Meet.Name != "Test meet" {
		t.Fatal("unique match not selected")
	}
	if sent.Load() != 0 || collected.Load() != 0 {
		t.Fatal("detect started publication")
	}
	if w := localPost(a, "/start", startBody, "https://external.example", a.csrf, uiAddress); w.Code != 403 {
		t.Fatal("external origin accepted")
	}
	if w := localPost(a, "/start", startBody, origin, "wrong", uiAddress); w.Code != 403 {
		t.Fatal("missing CSRF validation")
	}
	if w := localPost(a, "/start", startBody, origin, a.csrf, "external.example"); w.Code != 403 {
		t.Fatal("wrong Host accepted")
	}
	if w := localPost(a, "/start", startBody, origin, a.csrf, uiAddress); w.Code != 200 || strings.Contains(w.Body.String(), secret) {
		t.Fatal("start failed or secret leaked")
	}
	waitFor(t, func() bool { return collected.Load() >= 3 })
	if sent.Load() != 1 {
		t.Fatal("unchanged snapshots sent")
	}
	if err := a.start("2026/A/01", secret); err == nil {
		t.Fatal("target changed while running")
	}
	if err := a.detect(context.Background(), defaultSource); err == nil {
		t.Fatal("source changed while running")
	}
	changed.Store(true)
	waitFor(t, func() bool { return a.snapshot().Phase == "failed" })
	if sent.Load() != 1 {
		t.Fatal("changed meet sent")
	}
	if err := a.start("2026/B/01", secret); err == nil {
		t.Fatal("restarted without fresh detect")
	}
	if a.snapshot().LastSuccess == "" {
		t.Fatal("last success lost")
	}
	if s := a.snapshot(); s.SourceVerified || s.RunMeet != "Test meet" || s.RunPublication != "Another meet" {
		t.Fatal("failed run context lost or stale source accepted")
	}
	w := httptest.NewRecorder()
	a.ServeHTTP(w, httptest.NewRequest("GET", origin+"/", nil))
	if strings.Contains(w.Body.String(), secret) {
		t.Fatal("secret leaked in HTML")
	}
}

func TestAgentRetriesThenStopsOnConflict(t *testing.T) {
	var sent atomic.Int32
	a := testAgent(t, func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error) {
		return nil, "hash", nil
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		if sent.Add(1) == 1 {
			return sendReceipt{}, &sendError{retry: true, code: 503, message: "temporary"}
		}
		return sendReceipt{}, &sendError{code: 409, message: "conflict"}
	})
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.start("2026/A/01", strings.Repeat("x", 43)); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "failed" })
	time.Sleep(50 * time.Millisecond)
	if sent.Load() != 2 || a.snapshot().LastSuccess != "" {
		t.Fatal("conflict did not stop")
	}
	if s := a.snapshot(); s.ErrorCode != 409 || s.SourceVerified || s.Selected != "" || s.RunPublication != "Test meet" {
		t.Fatal("conflict did not invalidate the binding while retaining context")
	}
	if err := a.start("2026/A/01", strings.Repeat("x", 43)); err == nil {
		t.Fatal("conflict allowed restart without detection")
	}
}

func TestStopCancelsCollect(t *testing.T) {
	var started atomic.Bool
	a := testAgent(t, func(ctx context.Context, _ string, _ MeetIdentity) (map[string]json.RawMessage, string, error) {
		started.Store(true)
		<-ctx.Done()
		return nil, "", ctx.Err()
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		t.Error("send after stop")
		return sendReceipt{}, nil
	})
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.start("2026/A/01", strings.Repeat("x", 43)); err != nil {
		t.Fatal(err)
	}
	waitFor(t, started.Load)
	a.stop()
	waitFor(t, func() bool { return a.snapshot().Phase == "stopped" })
}

func TestAgentStartingThenThreeSuccessesAnd422(t *testing.T) {
	first := make(chan struct{})
	var collected, sent atomic.Int32
	a := testAgent(t, func(ctx context.Context, _ string, _ MeetIdentity) (map[string]json.RawMessage, string, error) {
		if collected.Add(1) == 1 {
			select {
			case <-first:
			case <-ctx.Done():
				return nil, "", ctx.Err()
			}
		}
		return nil, fmt.Sprint(collected.Load()), nil
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		n := sent.Add(1)
		if n == 4 {
			return sendReceipt{}, &sendError{code: 422, message: "Сервер отклонил данные (HTTP 422)."}
		}
		return sendReceipt{Published: true, Revision: fmt.Sprintf("r%d", n)}, nil
	})
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.start("2026/A/01", strings.Repeat("x", 43)); err != nil {
		t.Fatal(err)
	}
	if s := a.snapshot(); s.Phase != "starting" || s.LastContact != "" || s.LastSuccess != "" {
		t.Fatalf("premature confirmation: %+v", s)
	}
	close(first)
	waitFor(t, func() bool { return a.snapshot().Phase == "failed" })
	waitFor(t, func() bool { a.mu.Lock(); defer a.mu.Unlock(); return !a.activeLocked() })
	s := a.snapshot()
	if s.ErrorCode != 422 || s.Sent != 3 || s.Revision != "r3" || s.LastSuccess == "" || s.LastContact != s.LastSuccess || !s.SourceVerified || s.RunPublication != "Test meet" || !strings.Contains(s.Message, "остановлена") {
		t.Fatalf("wrong terminal state: %+v", s)
	}
	time.Sleep(50 * time.Millisecond)
	if sent.Load() != 4 {
		t.Fatal("terminal 422 was retried")
	}
}

func TestAgentHeartbeatUpdatesContactWithoutNewPublication(t *testing.T) {
	var sent atomic.Int32
	a := testAgent(t, func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error) {
		return nil, "unchanged", nil
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sent.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	a.deps.heartbeatInterval = 10 * time.Millisecond
	a.deps.heartbeat = func(context.Context, string, string) (sendReceipt, error) {
		return sendReceipt{Published: true, Revision: "r1"}, nil
	}
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.start("2026/A/01", strings.Repeat("x", 43)); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool {
		s := a.snapshot()
		return s.LastSuccess != "" && s.LastContact != s.LastSuccess
	})
	if s := a.snapshot(); s.Phase != "running" || s.Sent != 1 || sent.Load() != 1 {
		t.Fatalf("heartbeat was counted as a publication: %+v", s)
	}
}

func TestAgentRetriesLocalHeatConflictWithoutSending(t *testing.T) {
	var repaired atomic.Bool
	var sent atomic.Int32
	a := testAgent(t, func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error) {
		if !repaired.Load() {
			return nil, "", &SourceHeatConflict{EventNumber: "12"}
		}
		return nil, "valid", nil
	}, func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error) {
		sent.Add(1)
		return sendReceipt{Published: true, Revision: "r1"}, nil
	})
	if err := a.detect(context.Background(), defaultSource); err != nil {
		t.Fatal(err)
	}
	if err := a.start("2026/A/01", strings.Repeat("x", 43)); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return a.snapshot().Phase == "retry" })
	if s := a.snapshot(); sent.Load() != 0 || s.LastContact != "" || !strings.Contains(s.Message, "12") || !strings.Contains(s.Message, "рассев") {
		t.Fatalf("unexpected local conflict state: %+v", s)
	}
	repaired.Store(true)
	waitFor(t, func() bool { return a.snapshot().Phase == "running" })
	if sent.Load() != 1 {
		t.Fatal("repair did not resume publication")
	}
}
