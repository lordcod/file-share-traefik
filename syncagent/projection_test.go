package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func injectPrivateFields(v any) {
	switch row := v.(type) {
	case map[string]any:
		row["license"] = "SECRET-LICENSE-NO-TRANSFER"
		row["email"] = "SECRET-CONTACT-NO-TRANSFER"
		row["passport"] = "SECRET-PASSPORT-NO-TRANSFER"
		row["phone"] = "SECRET-PHONE-NO-TRANSFER"
		row["medical"] = map[string]any{"diagnosis": "SECRET-HEALTH-NO-TRANSFER"}
		for key, value := range row {
			if key != "medical" {
				injectPrivateFields(value)
			}
		}
	case []any:
		for _, v := range row {
			injectPrivateFields(v)
		}
	}
}

func privacyFixture() map[string]json.RawMessage {
	data := sampleReplies()
	data["/athletes"] = `[{"id":"10","firstname":"Имя","lastname":"Фамилия","clubid":"31","birthdate":"2014-08-03","license":"SECRET-LICENSE-NO-TRANSFER"}]`
	data["/results/1"] = `{"id":"900","status":5,"official":true,"agegroups":[{"id":"501","results":[{"id":"501","athleteid":"10","clubid":"31","heatid":"111","place":1,"swimtime":"31.22","qualcode":"Q","points":"500","splits":{"25":"15.01  (15.01)"},"license":"SECRET-LICENSE-NO-TRANSFER"}]}]}`
	data["/heats/byid/111"] = `{"id":"111","eventid":"900","code":"1","status":5,"entries":[{"id":"501","athleteid":"10","lane":2,"nametext":"Команда А","athletes":[{"id":"10","position":1,"fullname":"Имя Фамилия","phone":"SECRET-PHONE-NO-TRANSFER"}]}],"results":[]}`
	data["/medals"] = `{"categories":[{"name":"Общий зачёт","teams":[{"name":"Команда А","place":1,"medals":[1,2,3],"phone":"SECRET-PHONE-NO-TRANSFER"}]}]}`
	data["/pointscores/2"] = `{"id":2,"name":"Очки","categories":[{"name":"Юниоры","teams":[{"name":"Команда А","place":1,"points":42,"medical":"SECRET-NO-TRANSFER"}]}]}`
	data["/records/3"] = `{"id":3,"name":"Рекорд","records":[{"name":"Имя Фамилия","recordname":"50м","clubname":"Команда А","swimtime":"31.22","agetext":"14","meet":{"date":"2026-12-27","name":"Проверочный старт","phone":"SECRET-NO-TRANSFER"},"birthdate":"2014-08-03"}]}`
	resources := make(map[string]json.RawMessage, len(data))
	for path, raw := range data {
		var value any
		if err := json.Unmarshal([]byte(raw), &value); err != nil {
			panic(err)
		}
		injectPrivateFields(value)
		resources[path], _ = json.Marshal(value)
	}
	return resources
}

func TestProjectionDropsSensitiveFieldsEverywhereAndIsImmutable(t *testing.T) {
	raw := privacyFixture()
	before := make(map[string]json.RawMessage, len(raw))
	for path, data := range raw {
		before[path] = append(json.RawMessage(nil), data...)
	}
	projected, err := projectResources(raw)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(raw, before) || len(projected) != len(raw) {
		t.Fatal("projection must be a complete, non-mutating map copy")
	}
	for path, payload := range projected {
		for _, private := range []string{"SECRET-", `"license"`, `"email"`, `"passport"`, `"phone"`, `"medical"`, `"birthdate"`} {
			if bytes.Contains(payload, []byte(private)) {
				t.Errorf("projection leaked private field %s in %s", private, path)
			}
		}
	}
	var athletes []map[string]any
	if err := json.Unmarshal(projected["/athletes"], &athletes); err != nil {
		t.Fatal(err)
	}
	if athletes[0]["birthyear"] != float64(2014) || athletes[0]["firstname"] != "Имя" || athletes[0]["clubid"] != "31" {
		t.Fatalf("year-only athlete projection corrupted: %+v", athletes)
	}
	var result map[string]any
	if err := json.Unmarshal(projected["/results/1"], &result); err != nil {
		t.Fatal(err)
	}
	entry := result["agegroups"].([]any)[0].(map[string]any)["results"].([]any)[0].(map[string]any)
	if entry["swimtime"] != "31.22" || entry["qualcode"] != "Q" || entry["points"] != "500" ||
		entry["splits"].(map[string]any)["25"] != "15.01  (15.01)" || result["official"] != true {
		t.Fatalf("meaningful timing/qualifier fields lost: %+v", entry)
	}
	var heat map[string]any
	_ = json.Unmarshal(projected["/heats/byid/111"], &heat)
	if heat["status"] != float64(5) || heat["eventid"] != "900" {
		t.Fatalf("heat ID/status lost: %+v", heat)
	}
	leg := heat["entries"].([]any)[0].(map[string]any)["athletes"].([]any)[0].(map[string]any)
	if !reflect.DeepEqual(leg, map[string]any{"id": "10", "position": float64(1)}) {
		t.Fatalf("relay roster should contain only id and position: %+v", leg)
	}
	var medal map[string]any
	_ = json.Unmarshal(projected["/medals"], &medal)
	team := medal["categories"].([]any)[0].(map[string]any)["teams"].([]any)[0].(map[string]any)
	if !reflect.DeepEqual(team["medals"], []any{float64(1), float64(2), float64(3)}) {
		t.Fatalf("medal tally changed: %+v", team)
	}
	var record map[string]any
	_ = json.Unmarshal(projected["/records/3"], &record)
	rows := record["records"].([]any)
	if rows[0].(map[string]any)["swimtime"] != "31.22" ||
		rows[0].(map[string]any)["meet"].(map[string]any)["date"] != "2026-12-27" {
		t.Fatal("published record data lost")
	}
}

func TestProjectedHashIgnoresIrrelevantRawMetadata(t *testing.T) {
	a := privacyFixture()
	b := privacyFixture()
	var obj map[string]any
	_ = json.Unmarshal(b["/athletes"], &obj) // must be array: alter raw by string replacement below
	b["/athletes"] = bytes.ReplaceAll(b["/athletes"], []byte("SECRET-LICENSE-NO-TRANSFER"), []byte("DIFFERENT-PRIVATE-VALUE"))
	b["/globals"] = bytes.ReplaceAll(b["/globals"], []byte("SECRET-CONTACT-NO-TRANSFER"), []byte("OTHER-CONTACT"))
	b["/agegroups"] = bytes.ReplaceAll(b["/agegroups"], []byte("SECRET-PASSPORT-NO-TRANSFER"), []byte("OTHER-PASSPORT"))
	projectedA, errA := projectResources(a)
	projectedB, errB := projectResources(b)
	if errA != nil || errB != nil {
		t.Fatalf("projection failure: %v %v", errA, errB)
	}
	ha, _ := semanticHash(projectedA)
	hb, _ := semanticHash(projectedB)
	if ha != hb {
		t.Fatal("sensitive raw-only changes must not affect hash/upload")
	}
	a["/athletes"] = bytes.Replace(a["/athletes"], []byte("2014-08-03"), []byte("2014-12-01"), 1)
	changed, err := projectResources(a)
	if err != nil {
		t.Fatal(err)
	}
	hc, _ := semanticHash(changed)
	if hc != ha {
		t.Fatal("day/month DOB variation in the same year must not change hash")
	}
	a["/athletes"] = bytes.Replace(a["/athletes"], []byte("2014-12-01"), []byte("2015-01-01"), 1)
	changed, err = projectResources(a)
	if err != nil {
		t.Fatal(err)
	}
	hd, _ := semanticHash(changed)
	if hd == ha {
		t.Fatal("year change must change hash")
	}
}

func TestPrivacyProjectionRejectsUnknownResourcesAndMalformedBirthdates(t *testing.T) {
	if _, err := projectResources(map[string]json.RawMessage{"/unrelated/private": json.RawMessage(`{"phone":"secret"}`)}); !errors.Is(err, ErrIncomplete) {
		t.Fatalf("unknown path must fail closed: %v", err)
	}
	for _, birth := range []string{"2014/08/03", "2014-02-31", "SECRET-DOB", "2014-08-03T11:00:00"} {
		raw := json.RawMessage(`{"id":"10","birthdate":` + string(mustJSON(birth)) + `}`)
		if _, err := projectAthlete(raw); !errors.Is(err, ErrIncomplete) {
			t.Fatalf("unexpected acceptance of birthdate %q: %v", birth, err)
		}
	}
	if _, err := projectAthlete(json.RawMessage(`{"id":"10","birthdate":null}`)); err != nil {
		t.Fatalf("missing birthdate should not invent year: %v", err)
	}
}

func mustJSON(value string) []byte {
	data, _ := json.Marshal(value)
	return data
}

// Go parity check with the production Python adapter. Requires only local GETs
// and sends no data anywhere; JSON is passed to the child process via stdin.
// The ordinary Go test suite does not require Python or a running meet server.
func TestLiveProjectedBackendParity(t *testing.T) {
	base := os.Getenv("LIVE_INFO_BASE")
	if base == "" {
		t.Skip("LIVE_INFO_BASE not set")
	}
	python := filepath.Join("..", ".qa-venv", "Scripts", "python.exe")
	if _, err := os.Stat(python); err != nil {
		python = filepath.Join("..", ".qa-venv", "bin", "python")
		if _, err := os.Stat(python); err != nil {
			t.Skip("local backend Python environment unavailable")
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	f, err := newFetcher(base)
	if err != nil {
		t.Fatal(err)
	}
	defer f.client.CloseIdleConnections()
	raw := make(map[string]json.RawMessage)
	for _, path := range basePaths {
		data, err := f.get(ctx, path)
		if err != nil {
			t.Fatal(err)
		}
		raw[path] = data
	}
	numbers, heats, _, err := enumerateEvents(raw["/events"])
	if err != nil {
		t.Fatal(err)
	}
	scores, err := detailIDs(raw["/pointscores"], "/pointscores")
	if err != nil {
		t.Fatal(err)
	}
	records, err := detailIDs(raw["/records"], "/records")
	if err != nil {
		t.Fatal(err)
	}
	var paths []string
	for _, n := range numbers {
		paths = append(paths, "/entries/"+n, "/results/"+n)
	}
	for _, h := range heats {
		paths = append(paths, "/heats/byid/"+h)
	}
	for _, id := range scores {
		paths = append(paths, "/pointscores/"+id)
	}
	for _, id := range records {
		paths = append(paths, "/records/"+id)
	}
	for _, path := range paths {
		data, err := f.get(ctx, path)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		raw[path] = data
	}
	projected, err := projectResources(raw)
	if err != nil {
		t.Fatal(err)
	}
	payload, _ := json.Marshal(map[string]any{"raw": raw, "projected": projected})
	const compareScript = `import json,sys
sys.path.insert(0, '..')
from backend.athlete_pages.live_info import normalize_live_info
from backend.athlete_pages.standings import optional_tables
data=json.load(sys.stdin)
raw=normalize_live_info(data['raw'])
projected=normalize_live_info(data['projected'])
assert raw.meet == projected.meet, 'meet metadata changed'
for field in ('clubs','athletes','sessions','events','heats'):
    a = {x.id:x.model_dump(mode='json') for x in getattr(raw,field)}
    b = {x.id:x.model_dump(mode='json') for x in getattr(projected,field)}
    assert a == b, field+' changed'
def keyed_starts(items):
    return {(x.eventId,x.resultId,x.heatId,x.lane,x.athleteIds):x.model_dump(mode='json') for x in items}
assert keyed_starts(raw.starts) == keyed_starts(projected.starts), 'starts changed'
assert optional_tables(data['raw']) == optional_tables(data['projected']), 'Optional tables changed after projection'
assert all('birthdate' not in a for a in data['projected']['/athletes']), 'Full birthdate leaked'
assert all('birthyear' not in a or isinstance(a['birthyear'],int) for a in data['projected']['/athletes']), 'Invalid year'
print('PARITY_OK', len(raw.athletes),len(raw.events),len(raw.heats),len(raw.starts),len(data['raw']))`
	cmd := exec.CommandContext(ctx, python, "-c", compareScript)
	cmd.Stdin = bytes.NewReader(payload)
	output, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("live Python adapter parity failed: %v %s", err, string(output))
	}
	if !strings.Contains(string(output), "PARITY_OK") {
		t.Fatalf("live parity output unrecognized: %s", string(output))
	}
	t.Log(strings.TrimSpace(string(output)))
}
