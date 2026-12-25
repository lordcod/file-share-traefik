package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"reflect"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"
)

func sampleReplies() map[string]string {
	return map[string]string{
		"/globals":          `{"buildnr":86148,"name":"Мандариновый заплыв","city":"Мытищи","number":"","sessions":[{"number":1,"date":"2026-12-27","time":"10:00"}],"course":"2"}`,
		"/athletes":         `[{"id":"10","firstname":"Имя","lastname":"Фамилия","clubid":"31"}]`,
		"/clubs":            `[{"id":"31","name":"Команда"}]`,
		"/agegroups":        `{"buildnr":86148,"lastupdate":"before","501":{"id":"501","name":"11 лет"}}`,
		"/events":           `{"buildnr":86148,"lastupdate":"before","900":{"id":"900","eid":"900","number":1,"round":"1","gender":"2","heats":[{"id":"111","code":"1","status":2}]}}`,
		"/events/bysession": `{"buildnr":86148,"lastupdate":"before","sessions":[{"id":"700","number":1,"date":"2026-12-27","events":[{"id":"900","status":2,"heats":[{"id":"111","status":2}]}]}]}`,
		"/pointscores":      `[{"id":2,"name":"Очки"}]`,
		"/medals":           `{"categories":[],"buildnr":86148,"lastupdate":"before"}`,
		"/records":          `[{"id":3,"name":"Рекорд"}]`,
		"/entries/1":        `{"buildnr":86148,"id":"900","status":2,"lastupdate":"before","entries":[{"id":"501","athleteid":"10","clubid":"31"}]}`,
		"/results/1":        `{"buildnr":86148,"id":"900","status":2,"lastupdate":"before","agegroups":[{"id":"501","results":[]}]}`,
		"/heats/byid/111":   `{"id":"111","eventid":"900","code":"1","status":2,"entries":[{"id":"501","athleteid":"10","lane":2}],"results":[]}`,
		"/pointscores/2":    `{"id":2,"name":"Очки","categories":[],"lastupdate":"before"}`,
		"/records/3":        `{"id":3,"name":"Рекорд","records":[]}`,
	}
}

func TestLocalHeatConflictPreflight(t *testing.T) {
	resources := map[string]json.RawMessage{
		"/events":         json.RawMessage(`{"900":{"id":"900","number":68}}`),
		"/heats/byid/111": json.RawMessage(`{"id":"111","eventid":"900","entries":[{"id":"501"}],"results":[{"id":"501"}]}`),
		"/heats/byid/112": json.RawMessage(`{"id":"112","eventid":"900","entries":[{"id":"501"}],"results":[]}`),
	}
	err := validateHeatAssignments(resources)
	var conflict *SourceHeatConflict
	if !errors.As(err, &conflict) || conflict.EventNumber != "68" {
		t.Fatalf("expected safely classified event 68 heat conflict, got %v", err)
	}
	if strings.Contains(err.Error(), "501") || strings.Contains(err.Error(), "900") {
		t.Fatal("raw start/event ID must not appear in UI")
	}
	delete(resources, "/heats/byid/112")
	if err := validateHeatAssignments(resources); err != nil {
		t.Fatalf("entries and results in same heat should be allowed: %v", err)
	}
	resources["/events"] = json.RawMessage(`{"900":{"id":"900","number":68},"901":{"id":"901","number":69}}`)
	resources["/heats/byid/112"] = json.RawMessage(`{"id":"112","eventid":"901","entries":[{"id":"501"}],"results":[]}`)
	if err := validateHeatAssignments(resources); err != nil {
		t.Fatalf("same start ID in another event should be allowed: %v", err)
	}
}

func fixtureServer(t *testing.T, data map[string]string, mutate func(path string, counter int, payload string) (int, string)) (*httptest.Server, *[]string) {
	t.Helper()
	var mu sync.Mutex
	paths := []string{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("unexpected method %s", r.Method)
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		mu.Lock()
		paths = append(paths, r.URL.Path)
		counter := len(paths)
		payload, found := data[r.URL.Path]
		mu.Unlock()
		if !found {
			http.Error(w, "not found", http.StatusNotFound)
			return
		}
		status := http.StatusOK
		if mutate != nil {
			status, payload = mutate(r.URL.Path, counter, payload)
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(payload))
	}))
	t.Cleanup(server.Close)
	return server, &paths
}

func inspectFixture(t *testing.T, base string) MeetIdentity {
	t.Helper()
	id, err := Inspect(context.Background(), base)
	if err != nil {
		t.Fatalf("Inspect: %v", err)
	}
	if id.Name != "Мандариновый заплыв" || id.City != "Мытищи" || id.Anchor != "700" ||
		id.Number != "" || len(id.Fingerprint) != 64 || !reflect.DeepEqual(id.Dates, []string{"2026-12-27"}) {
		t.Fatalf("unexpected identity: %+v", id)
	}
	return id
}

func TestInspectCollectCompleteAndSequential(t *testing.T) {
	server, paths := fixtureServer(t, sampleReplies(), nil)
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if err != nil {
		t.Fatal(err)
	}
	if len(hash) != 64 || len(resources) != 14 {
		t.Fatalf("unexpected hash/resources: %s (%d)", hash, len(resources))
	}
	want := append([]string{"/globals", "/events/bysession"}, basePaths...)
	want = append(want, "/entries/1", "/results/1", "/heats/byid/111", "/pointscores/2", "/records/3",
		"/globals", "/events/bysession", "/events")
	if !reflect.DeepEqual(*paths, want) {
		t.Fatalf("GET order: got %v, want %v", *paths, want)
	}
	if !json.Valid(resources["/events"]) || bytes.Contains(resources["/events"], []byte("lastupdate")) {
		t.Fatal("collector must send the sanitized event projection, without volatile metadata")
	}
}

func TestTopLevelLastupdateDoesNotChangeSemanticHash(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(_ string, count int, body string) (int, string) {
		return 200, strings.ReplaceAll(body, `"lastupdate":"before"`, fmt.Sprintf(`"lastupdate":"tick-%d"`, count))
	})
	id := inspectFixture(t, server.URL)
	_, first, err := Collect(context.Background(), server.URL, id)
	if err != nil {
		t.Fatal(err)
	}
	_, second, err := Collect(context.Background(), server.URL, id)
	if err != nil {
		t.Fatal(err)
	}
	if first != second {
		t.Fatalf("lastupdate should be excluded: %s != %s", first, second)
	}
	// Nonvolatile values must still affect the hash.
	copy := sampleReplies()
	copy["/medals"] = `{"buildnr":86148,"categories":[{"name":"Чемпионат","teams":[]}],"lastupdate":"after"}`
	modified, _ := fixtureServer(t, copy, nil)
	_, third, err := Collect(context.Background(), modified.URL, id)
	if err != nil || third == first {
		t.Fatalf("nonvolatile changes must change hash: %v", err)
	}
}

func TestSwitchMeetDuringCollectionIsTyped(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, n int, original string) (int, string) {
		if path == "/globals" && n > 9 { // after the initial nine base fetches
			return 200, strings.Replace(original, "Мандариновый заплыв", "Другой заплыв", 1)
		}
		return 200, original
	})
	id := inspectFixture(t, server.URL)
	_, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrMeetChanged) || hash != "" {
		t.Fatalf("expected ErrMeetChanged, got hash=%q error=%v", hash, err)
	}
}

func TestSwitchWithMissingChildClassifiedAsMeetChanged(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, n int, original string) (int, string) {
		if path == "/results/1" {
			return http.StatusNotFound, `{}`
		}
		if path == "/globals" && n > 12 {
			return 200, strings.Replace(original, "Мандариновый заплыв", "Другое соревнование", 1)
		}
		return 200, original
	})
	id := inspectFixture(t, server.URL)
	_, _, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrMeetChanged) {
		t.Fatalf("expected switch classification on 404 during meet swap, got %v", err)
	}
}

func TestChangeInProgrammeWithoutIdentityChangeRejected(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, n int, original string) (int, string) {
		if path == "/events" && n > 10 {
			return 200, strings.Replace(original, `"status":2`, `"status":5`, 1)
		}
		return 200, original
	})
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) || errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
		t.Fatalf("normal event status update must be retryable, resources=%v hash=%q error=%v", resources != nil, hash, err)
	}
}

func TestChangeInGroupedProgrammeWithoutIdentityChangeIsRetryable(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, n int, original string) (int, string) {
		if path == "/events/bysession" && n > 10 {
			return 200, strings.Replace(original, `"status":2`, `"status":4`, 1)
		}
		return 200, original
	})
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) || errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
		t.Fatalf("changed session event status should cause retry: %v", err)
	}
}

func TestScheduleChangeDuringCollectionIsRetryable(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, n int, original string) (int, string) {
		if path == "/globals" && n > 10 {
			return 200, strings.Replace(original, `"time":"10:00"`, `"time":"10:15"`, 1)
		}
		return 200, original
	})
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) || errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
		t.Fatalf("same meet changed schedule must be retried: %v", err)
	}
}

func TestLaterSessionAddedAfterPairingRetainsStableIdentity(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, nil)
	expected := inspectFixture(t, server.URL)
	// This is an update between two complete poll cycles, not a mid-cycle
	// mutation. A newer session should not invalidate the user's pairing.
	data["/globals"] = strings.Replace(data["/globals"],
		`"date":"2026-12-27","time":"10:00"}]`,
		`"date":"2026-12-27","time":"10:00"},{"number":2,"date":"2026-12-28","time":"11:00"}]`, 1)
	data["/events/bysession"] = strings.Replace(data["/events/bysession"],
		`"status":2}]}]}`, `"status":2}]},{"id":"701","number":2,"date":"2026-12-28","events":[]}]}`, 1)
	updated, err := Inspect(context.Background(), server.URL)
	if err != nil {
		t.Fatalf("Inspect updated meet: %v", err)
	}
	if !identityEqual(expected, updated) || expected.Fingerprint != updated.Fingerprint ||
		!reflect.DeepEqual(updated.Dates, []string{"2026-12-27", "2026-12-28"}) {
		t.Fatalf("later session changed stable identity: old=%+v updated=%+v", expected, updated)
	}
	resources, hash, err := Collect(context.Background(), server.URL, expected)
	if err != nil || len(resources) != 14 || len(hash) != 64 {
		t.Fatalf("new stable cycle with later session should succeed: %v resources=%d", err, len(resources))
	}
	// Catalog pairing accepts partial date overlap; a session addition must
	// not hide the correct candidate.
	if len(MatchCatalog(updated, []CatalogEntry{{Title: updated.Name, SessionDates: expected.Dates}})) != 1 {
		t.Fatal("catalog should match an overlapping session date")
	}
}

func TestNewLaterSessionMidCollectionIsRetryable(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, n int, original string) (int, string) {
		if n > 10 && path == "/globals" {
			return 200, strings.Replace(original, `"date":"2026-12-27","time":"10:00"}]`,
				`"date":"2026-12-27","time":"10:00"},{"number":2,"date":"2026-12-28","time":"11:00"}]`, 1)
		}
		if n > 10 && path == "/events/bysession" {
			return 200, strings.Replace(original, `"status":2}]}]}`,
				`"status":2}]},{"id":"701","number":2,"date":"2026-12-28","events":[]}]}`, 1)
		}
		return 200, original
	})
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) || errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
		t.Fatalf("new later session during poll should cause retry, got %v", err)
	}
}

func TestPartialFailureDoesNotReturnResources(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, _ int, body string) (int, string) {
		if path == "/records/3" {
			return 503, `{}`
		}
		return 200, body
	})
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) || resources != nil || hash != "" {
		t.Fatalf("expected all-or-nothing failure, resources=%v hash=%q error=%v", resources != nil, hash, err)
	}
}

func TestWrongChildIdentityFailsClosed(t *testing.T) {
	data := sampleReplies()
	data["/entries/1"] = `{"id":"999","entries":[]}`
	server, _ := fixtureServer(t, data, nil)
	id := inspectFixture(t, server.URL)
	_, _, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) {
		t.Fatalf("expected wrong event identity failure, got %v", err)
	}
}

func TestRejectInvalidSourceURLs(t *testing.T) {
	for _, source := range []string{
		"https://example.com", "http://8.8.8.8:3001", "http://169.254.1.1:3001",
		"http://localhost:3001/base", "http://user:pass@127.0.0.1:3001",
		"file:///etc/hosts", "http://127.0.0.1:99999", "http://localhost:3001?token=1",
	} {
		if _, err := Inspect(context.Background(), source); err == nil {
			t.Errorf("source URL %q unexpectedly accepted", source)
		}
	}
	for _, valid := range []string{"http://127.0.0.1:3001", "http://10.1.2.3:3001", "http://192.168.10.1:3001", "http://[::1]:3001"} {
		if _, err := safeSourceURL(valid); err != nil {
			t.Errorf("private URL %q rejected: %v", valid, err)
		}
	}
}

func TestRedirectIsNotFollowed(t *testing.T) {
	targetRequests := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/globals" {
			http.Redirect(w, r, "/target", http.StatusFound)
			return
		}
		targetRequests++
		_, _ = w.Write([]byte(`{}`))
	}))
	defer server.Close()
	_, err := Inspect(context.Background(), server.URL)
	if !errors.Is(err, ErrIncomplete) || targetRequests != 0 {
		t.Fatalf("redirect was followed or not rejected: %v, target requests=%d", err, targetRequests)
	}
}

func TestCanceledRequestDoesNotContinue(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, nil)
	id := inspectFixture(t, server.URL)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, _, err := Collect(ctx, server.URL, id)
	if !errors.Is(err, ErrIncomplete) {
		t.Fatalf("expected failed GET for canceled context: %v", err)
	}
}

func TestCatalogExactTitleOverlappingDatesAndAmbiguity(t *testing.T) {
	entries := []CatalogEntry{
		{ID: "2026/A/1", Title: "  МАНДАРИНОВЫЙ  заплыв ", SessionDates: []string{"2026-12-27"}},
		{ID: "2026/A/2", Title: "Мандариновый заплыв", SessionDates: []string{"2026-12-28"}},
		{ID: "2026/A/3", Title: "Мандариновый заплыв", SessionDates: nil},
	}
	id := MeetIdentity{Name: "Мандариновый заплыв", Dates: []string{"2026-12-27"}}
	matches := MatchCatalog(id, entries)
	if len(matches) != 1 || matches[0].ID != "2026/A/1" {
		t.Fatalf("exact match failed: %+v", matches)
	}
	if len(MatchCatalog(MeetIdentity{Name: id.Name, Dates: []string{"2026-12-29"}}, entries)) != 0 {
		t.Fatal("mismatched dates must require manual pairing")
	}
	if len(MatchCatalog(MeetIdentity{Name: id.Name, Dates: nil}, entries)) != 0 {
		t.Fatal("missing dates must not match")
	}
	entries = append(entries, CatalogEntry{ID: "2026/A/4", Title: "Мандариновый заплыв", SessionDates: id.Dates})
	if len(MatchCatalog(id, entries)) != 2 {
		t.Fatal("ambiguous overlapping matches must be reported for manual choice")
	}
	multiDay := MeetIdentity{Name: id.Name, Dates: []string{"2026-12-27", "2026-12-28"}}
	if got := MatchCatalog(multiDay, entries); len(got) != 3 {
		t.Fatalf("partially overlapping date sets must match all candidates: %+v", got)
	}
	if got := MatchCatalog(id, []CatalogEntry{{ID: "x", Title: "Other meet", SessionDates: id.Dates}}); len(got) != 0 {
		t.Fatal("matching dates without matching title must not be automatic")
	}
}

func TestStableIdentityIgnoresAnchorAndOldFingerprint(t *testing.T) {
	base := MeetIdentity{Name: "  Кубок  ВОДНЫЙ ", City: "Москва", Number: "007", Dates: []string{"2026-12-25", "2026-12-26"},
		Anchor: "first-session-10", Fingerprint: "legacy-first-day-hash"}
	newProgramme := MeetIdentity{Name: "кубок водный", City: "москва", Number: "007", Dates: []string{"2026-12-26", "2026-12-27"},
		Anchor: "completely-new-session-id", Fingerprint: "different-hash"}
	if !identityEqual(base, newProgramme) || !expectedMatches(base, newProgramme) {
		t.Fatal("changed programme, internal session ID and first date must preserve same meet")
	}
	withoutNumber := newProgramme
	withoutNumber.Number = ""
	if !identityEqual(base, withoutNumber) {
		t.Fatal("missing optional number must not reject matching name/city/dates")
	}
	for label, change := range map[string]func(*MeetIdentity){
		"name":   func(a *MeetIdentity) { a.Name = "Другой кубок" },
		"city":   func(a *MeetIdentity) { a.City = "Казань" },
		"number": func(a *MeetIdentity) { a.Number = "008" },
		"dates":  func(a *MeetIdentity) { a.Dates = []string{"2027-01-03"} },
	} {
		actual := newProgramme
		change(&actual)
		if identityEqual(base, actual) || expectedMatches(base, actual) {
			t.Errorf("different meet accepted with changed %s", label)
		}
	}
	if identityEqual(base, MeetIdentity{City: base.City, Dates: base.Dates}) {
		t.Fatal("name is mandatory, never match unverified identity")
	}
}

func TestCollectAfterRenumberingFirstSessionDoesNotStop(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, nil)
	previous := inspectFixture(t, server.URL)
	data["/events/bysession"] = strings.ReplaceAll(data["/events/bysession"], `"id":"700"`, `"id":"870"`)
	current, err := Inspect(context.Background(), server.URL)
	if err != nil {
		t.Fatal(err)
	}
	if current.Anchor == previous.Anchor || current.Fingerprint == previous.Fingerprint || !identityEqual(previous, current) {
		t.Fatal("renumbered session should change old marker but not general identity")
	}
	resources, hash, err := Collect(context.Background(), server.URL, previous)
	if err != nil || len(resources) != 14 || len(hash) != 64 {
		t.Fatalf("same meet with renumbered session should be collected: %v", err)
	}
}

func TestSessionIDChangesMidReadReturnRetryNotMeetChanged(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, counter int, original string) (int, string) {
		if path == "/events/bysession" && counter > 12 {
			return http.StatusOK, strings.Replace(original, `"id":"700"`, `"id":"999"`, 1)
		}
		return http.StatusOK, original
	})
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if !errors.Is(err, ErrIncomplete) || errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
		t.Fatalf("programme edits mid-read must trigger retry, not terminal stop: %v", err)
	}
}

func TestMissingChildDuringSessionReseedingIsRetryable(t *testing.T) {
	data := sampleReplies()
	server, _ := fixtureServer(t, data, func(path string, counter int, original string) (int, string) {
		if path == "/results/1" {
			return http.StatusNotFound, `{}`
		}
		if path == "/events/bysession" && counter > 12 {
			return http.StatusOK, strings.Replace(original, `"id":"700"`, `"id":"999"`, 1)
		}
		return http.StatusOK, original
	})
	previous := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, previous)
	if !errors.Is(err, ErrIncomplete) || errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
		t.Fatalf("404 during programme reseeding must retry, not invalidate meet: %v", err)
	}
}

func TestSameNamedDifferentMeetIsRejectedByCityNumberOrDate(t *testing.T) {
	for label, change := range map[string]func(map[string]string){
		"city": func(data map[string]string) {
			data["/globals"] = strings.Replace(data["/globals"], "Мытищи", "Казань", 1)
		},
		"meet_number": func(data map[string]string) {
			data["/globals"] = strings.Replace(data["/globals"], `"number":""`, `"number":"2"`, 1)
		},
		"disjoint_dates": func(data map[string]string) {
			data["/globals"] = strings.ReplaceAll(data["/globals"], "2026-12-27", "2026-12-29")
			data["/events/bysession"] = strings.ReplaceAll(data["/events/bysession"], "2026-12-27", "2026-12-29")
		},
	} {
		t.Run(label, func(t *testing.T) {
			data := sampleReplies()
			server, _ := fixtureServer(t, data, nil)
			initial := inspectFixture(t, server.URL)
			// A previously unknown source number is not a mismatch. Test a
			// genuinely different number when both sides expose one.
			if label == "meet_number" {
				initial.Number = "1"
			}
			change(data)
			resources, hash, err := Collect(context.Background(), server.URL, initial)
			if !errors.Is(err, ErrMeetChanged) || resources != nil || hash != "" {
				t.Fatalf("different meet must not send data: %v", err)
			}
		})
	}
}

func TestConflictingHeatAssignmentsPassThroughCollector(t *testing.T) {
	data := sampleReplies()
	data["/events"] = strings.Replace(data["/events"], `"code":"1","status":2}`, `"code":"1","status":2},{"id":"112","code":"2","status":2}`, 1)
	data["/events/bysession"] = strings.Replace(data["/events/bysession"], `"id":"111","status":2}`, `"id":"111","status":2},{"id":"112","status":2}`, 1)
	data["/heats/byid/112"] = `{"id":"112","eventid":"900","code":"2","status":2,"entries":[{"id":"501","athleteid":"10","lane":3}],"results":[]}`
	server, _ := fixtureServer(t, data, nil)
	id := inspectFixture(t, server.URL)
	resources, hash, err := Collect(context.Background(), server.URL, id)
	if err != nil || len(hash) != 64 {
		t.Fatalf("same start in two heats should reach backend for resolution: %v", err)
	}
	for _, path := range []string{"/heats/byid/111", "/heats/byid/112"} {
		obj, err := object(resources[path], path)
		if err != nil {
			t.Fatalf("missing heat evidence %s: %v", path, err)
		}
		entries, err := array(obj["entries"], path+".entries")
		if err != nil || len(entries) != 1 {
			t.Fatalf("heat evidence was dropped at %s: %v", path, err)
		}
		entry, _ := object(entries[0], "entry")
		if str(entry["id"]) != "501" {
			t.Fatalf("start changed at %s", path)
		}
	}
}

func TestFetchCatalogEnvelope(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"schemaVersion":1,"generatedAt":"2026-12-25T10:00:00Z","competitions":[{"id":"2026/GNP/01","title":"Проверочный старт","url":"/2026/GNP/01/index.html","year":2026,"sessionDates":["2026-12-27"]}]}`))
	}))
	defer server.Close()
	entries, err := FetchCatalog(context.Background(), server.URL+"/catalog.json")
	if err != nil || len(entries) != 1 || entries[0].Year != 2026 || entries[0].SessionDates[0] != "2026-12-27" {
		t.Fatalf("catalog decoding: %+v, %v", entries, err)
	}
}

func TestSemanticHashIgnoresObjectKeyOrderNotMeaning(t *testing.T) {
	a := map[string]json.RawMessage{"/x": json.RawMessage(`{"b":2,"lastupdate":"A","a":[1,2]}`)}
	b := map[string]json.RawMessage{"/x": json.RawMessage(`{"a":[1,2],"lastupdate":"B","b":2}`)}
	ha, err1 := semanticHash(a)
	hb, err2 := semanticHash(b)
	if err1 != nil || err2 != nil || ha != hb {
		t.Fatalf("semantic hash should ignore object order/lastupdate: %v %v", err1, err2)
	}
	b["/x"] = json.RawMessage(`{"b":2,"a":[2,1]}`)
	hc, _ := semanticHash(b)
	if hc == ha {
		t.Fatal("array order affects meaning")
	}
}

func TestLiveInfoSmoke(t *testing.T) {
	base := os.Getenv("LIVE_INFO_BASE")
	if base == "" {
		t.Skip("set LIVE_INFO_BASE to run a read-only smoke on an active Meet Manager")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	id, err := Inspect(ctx, base)
	if err != nil {
		t.Fatalf("live Inspect failed: %v", err)
	}
	resources, hash, err := Collect(ctx, base, id)
	if err != nil {
		t.Fatalf("live Collect failed: %v", err)
	}
	paths := make([]string, 0, len(resources))
	for p := range resources {
		paths = append(paths, p)
	}
	sort.Strings(paths)
	var eventMap map[string]json.RawMessage
	_ = json.Unmarshal(resources["/events"], &eventMap)
	t.Logf("read-only: dates=%v, resources=%d, event object fields=%d, semantic hash=%s, first path=%s", id.Dates, len(resources), len(eventMap), hash, paths[0])
}
