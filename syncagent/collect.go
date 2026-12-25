package main

// Read-only collection from Splash Meet Manager's Live Info Server.
// No request in this file can write to Meet Manager or publish a competition.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

type MeetIdentity struct {
	Name        string   `json:"name"`
	City        string   `json:"city"`
	Number      string   `json:"number"`
	Anchor      string   `json:"anchor"`
	Fingerprint string   `json:"fingerprint"`
	Dates       []string `json:"dates"`
}

type CatalogEntry struct {
	ID           string   `json:"id"`
	Title        string   `json:"title"`
	URL          string   `json:"url"`
	Year         int      `json:"year"`
	SessionDates []string `json:"sessionDates"`
}

var (
	ErrMeetChanged = errors.New("Live Info competition changed while collecting")
	ErrIncomplete  = errors.New("Live Info collection incomplete")
)

// SourceHeatConflict is retained for compatibility with the agent's older
// error-display code. Collect no longer raises it: ambiguous start-to-heat
// assignments must be sent to the backend for evidence-based resolution.
type SourceHeatConflict struct {
	EventNumber string
}

func (e *SourceHeatConflict) Error() string {
	return "Live Info показывает одну заявку в нескольких заплывах дистанции №" + e.EventNumber + ". Проверьте рассев в Meet Manager и перезапустите Live Info. Повторим проверку."
}

const (
	collectionLimit = 21 << 20
	requestTimeout  = 6 * time.Second
)

var numericID = regexp.MustCompile(`^[0-9]+$`)

var basePaths = []string{
	"/globals", "/athletes", "/clubs", "/agegroups", "/events",
	"/events/bysession", "/pointscores", "/medals", "/records",
}

type fetcher struct {
	base   string
	client *http.Client
	used   int64
	limit  int64
}

func normalizeText(value string) string {
	return strings.Join(strings.Fields(strings.ToLower(value)), " ")
}

func safeSourceURL(raw string) (string, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u == nil || (u.Scheme != "http" && u.Scheme != "https") ||
		u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" ||
		(u.Path != "" && u.Path != "/") || u.Opaque != "" {
		return "", fmt.Errorf("invalid Live Info source URL")
	}
	host := strings.ToLower(u.Hostname())
	if host != "localhost" {
		ip, err := netip.ParseAddr(host)
		if err != nil || !(ip.Unmap().IsLoopback() || ip.Unmap().IsPrivate()) {
			return "", fmt.Errorf("Live Info source must be a loopback/private IP or localhost")
		}
	}
	if port := u.Port(); port != "" {
		n, err := strconv.Atoi(port)
		if err != nil || n < 1 || n > 65535 {
			return "", fmt.Errorf("invalid Live Info source port")
		}
	}
	return strings.TrimRight(u.String(), "/"), nil
}

func newHTTPClient() *http.Client {
	return &http.Client{
		Timeout: requestTimeout,
		Transport: &http.Transport{
			Proxy: nil, // Do not route a local Meet Manager connection through a proxy.
			DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
				host, port, err := net.SplitHostPort(addr)
				if err != nil {
					return nil, err
				}
				if strings.EqualFold(host, "localhost") {
					host = "127.0.0.1"
				} else {
					ip, err := netip.ParseAddr(host)
					if err != nil || !(ip.Unmap().IsLoopback() || ip.Unmap().IsPrivate()) {
						return nil, fmt.Errorf("refused non-private Live Info destination")
					}
				}
				return (&net.Dialer{Timeout: requestTimeout}).DialContext(ctx, network, net.JoinHostPort(host, port))
			},
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

func newFetcher(base string) (*fetcher, error) {
	valid, err := safeSourceURL(base)
	if err != nil {
		return nil, err
	}
	return &fetcher{base: valid, client: newHTTPClient(), limit: collectionLimit}, nil
}

func (f *fetcher) get(ctx context.Context, path string) (json.RawMessage, error) {
	if !strings.HasPrefix(path, "/") || strings.ContainsAny(path, "?#") {
		return nil, fmt.Errorf("invalid resource path %q", path)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, f.base+path, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Accept-Encoding", "identity")
	resp, err := f.client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("%w: GET %s: %v", ErrIncomplete, path, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("%w: GET %s returned HTTP %d", ErrIncomplete, path, resp.StatusCode)
	}
	remaining := f.limit - f.used
	if remaining < 1 || resp.ContentLength > remaining {
		return nil, fmt.Errorf("%w: Live Info response exceeds 21 MiB cumulative limit", ErrIncomplete)
	}
	payload, err := io.ReadAll(io.LimitReader(resp.Body, remaining+1))
	if err != nil || int64(len(payload)) > remaining {
		return nil, fmt.Errorf("%w: failed or oversized GET %s: %v", ErrIncomplete, path, err)
	}
	f.used += int64(len(payload))
	if !json.Valid(payload) {
		return nil, fmt.Errorf("%w: GET %s did not contain valid JSON", ErrIncomplete, path)
	}
	var top any
	if err := json.Unmarshal(payload, &top); err != nil {
		return nil, fmt.Errorf("%w: GET %s invalid JSON: %v", ErrIncomplete, path, err)
	}
	switch top.(type) {
	case map[string]any, []any:
	default:
		return nil, fmt.Errorf("%w: GET %s must return JSON object or array", ErrIncomplete, path)
	}
	return json.RawMessage(payload), nil
}

func object(raw json.RawMessage, path string) (map[string]json.RawMessage, error) {
	var obj map[string]json.RawMessage
	if err := json.Unmarshal(raw, &obj); err != nil || obj == nil {
		return nil, fmt.Errorf("%w: %s must be an object", ErrIncomplete, path)
	}
	return obj, nil
}

func array(raw json.RawMessage, path string) ([]json.RawMessage, error) {
	var items []json.RawMessage
	if err := json.Unmarshal(raw, &items); err != nil || items == nil && string(bytes.TrimSpace(raw)) != "[]" {
		return nil, fmt.Errorf("%w: %s must be an array", ErrIncomplete, path)
	}
	return items, nil
}

func str(raw json.RawMessage) string {
	if len(raw) == 0 || bytes.Equal(bytes.TrimSpace(raw), []byte("null")) {
		return ""
	}
	var s string
	if json.Unmarshal(raw, &s) == nil {
		return strings.TrimSpace(s)
	}
	var n json.Number
	if json.Unmarshal(raw, &n) == nil {
		return n.String()
	}
	return ""
}

func requiredID(raw json.RawMessage, label string) (string, error) {
	id := str(raw)
	if !numericID.MatchString(id) {
		return "", fmt.Errorf("%w: invalid %s ID", ErrIncomplete, label)
	}
	return id, nil
}

func parseDates(raw json.RawMessage) ([]string, error) {
	sessions, err := array(raw, "globals.sessions")
	if err != nil || len(sessions) == 0 {
		return nil, fmt.Errorf("%w: no sessions in /globals", ErrIncomplete)
	}
	dates := map[string]struct{}{}
	for _, session := range sessions {
		obj, err := object(session, "globals.session")
		if err != nil {
			return nil, err
		}
		day := str(obj["date"])
		if d, err := time.Parse("2006-01-02", day); err != nil || d.Format("2006-01-02") != day {
			return nil, fmt.Errorf("%w: bad session date %q", ErrIncomplete, day)
		}
		dates[day] = struct{}{}
	}
	res := make([]string, 0, len(dates))
	for day := range dates {
		res = append(res, day)
	}
	sort.Strings(res)
	return res, nil
}

func fromGlobalsAndSessions(globals, bySession json.RawMessage) (MeetIdentity, error) {
	g, err := object(globals, "/globals")
	if err != nil {
		return MeetIdentity{}, err
	}
	bs, err := object(bySession, "/events/bysession")
	if err != nil {
		return MeetIdentity{}, err
	}
	name := str(g["name"])
	if name == "" {
		return MeetIdentity{}, fmt.Errorf("%w: Live Info meet has no name", ErrIncomplete)
	}
	dates, err := parseDates(g["sessions"])
	if err != nil {
		return MeetIdentity{}, err
	}
	sessions, err := array(bs["sessions"], "events/bysession.sessions")
	if err != nil || len(sessions) == 0 {
		return MeetIdentity{}, fmt.Errorf("%w: no sessions in /events/bysession", ErrIncomplete)
	}
	firstKey, anchor := "", ""
	for _, session := range sessions {
		s, err := object(session, "events/bysession.session")
		if err != nil {
			return MeetIdentity{}, err
		}
		id, err := requiredID(s["id"], "session")
		if err != nil {
			return MeetIdentity{}, err
		}
		day := str(s["date"])
		if _, err := time.Parse("2006-01-02", day); err != nil {
			return MeetIdentity{}, fmt.Errorf("%w: invalid grouped session date", ErrIncomplete)
		}
		number, err := requiredID(s["number"], "session.number")
		if err != nil {
			return MeetIdentity{}, err
		}
		n, _ := strconv.Atoi(number)
		key := fmt.Sprintf("%s/%010d", day, n)
		if firstKey == "" || key < firstKey {
			firstKey, anchor = key, id
		}
	}
	identity := MeetIdentity{Name: name, City: str(g["city"]), Number: str(g["number"]), Anchor: anchor, Dates: dates}
	// Compatible with backend.app.live_identity: JSON array of name, city,
	// number, earliest date, first bysession ID, then SHA-256.
	parts := []string{normalizeText(identity.Name), normalizeText(identity.City), identity.Number, dates[0], anchor}
	encoded, _ := marshalNoHTML(parts)
	hash := sha256.Sum256(encoded)
	identity.Fingerprint = hex.EncodeToString(hash[:])
	return identity, nil
}

func marshalNoHTML(value any) ([]byte, error) {
	var b bytes.Buffer
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	if err := e.Encode(value); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(b.Bytes(), []byte("\n")), nil
}

func identityEqual(a, b MeetIdentity) bool {
	return sameGeneralMeet(a, b)
}

func expectedMatches(expected, actual MeetIdentity) bool {
	return sameGeneralMeet(expected, actual)
}

// A session's internal ID, initial date and old SHA fingerprint are *not*
// stable identifiers: events, session ordering and programme dates change
// during competition preparation. Preserve these fields on disk for existing
// connections, but use only the general meet signals for comparison.
//
// A name is required and must match. City/meet number disambiguate when both
// sides expose them; a missing field is not evidence of a changed meet.
// Whenever both sets of dates are known, an overlap is necessary to avoid
// accidentally switching to a same-name meet on a different day.
func sameGeneralMeet(a, b MeetIdentity) bool {
	if normalizeText(a.Name) == "" || normalizeText(b.Name) == "" ||
		normalizeText(a.Name) != normalizeText(b.Name) {
		return false
	}
	if ac, bc := normalizeText(a.City), normalizeText(b.City); ac != "" && bc != "" && ac != bc {
		return false
	}
	if a.Number != "" && b.Number != "" && strings.TrimSpace(a.Number) != strings.TrimSpace(b.Number) {
		return false
	}
	if len(a.Dates) > 0 && len(b.Dates) > 0 && !datesOverlap(a.Dates, b.Dates) {
		return false
	}
	return true
}

func Inspect(ctx context.Context, base string) (MeetIdentity, error) {
	f, err := newFetcher(base)
	if err != nil {
		return MeetIdentity{}, err
	}
	defer f.client.CloseIdleConnections()
	g, err := f.get(ctx, "/globals")
	if err != nil {
		return MeetIdentity{}, err
	}
	bs, err := f.get(ctx, "/events/bysession")
	if err != nil {
		return MeetIdentity{}, err
	}
	return fromGlobalsAndSessions(g, bs)
}

func enumerateEvents(raw json.RawMessage) ([]string, []string, map[string]string, error) {
	obj, err := object(raw, "/events")
	if err != nil {
		return nil, nil, nil, err
	}
	numbers, heats := []string{}, []string{}
	heatEvents := map[string]string{}
	seenNumbers := map[string]bool{}
	for key, data := range obj {
		if key == "buildnr" || key == "lastupdate" {
			continue
		}
		if !numericID.MatchString(key) {
			return nil, nil, nil, fmt.Errorf("%w: invalid event key %q", ErrIncomplete, key)
		}
		event, err := object(data, "event")
		if err != nil {
			return nil, nil, nil, err
		}
		id, err := requiredID(event["id"], "event")
		if err != nil || id != key {
			return nil, nil, nil, fmt.Errorf("%w: event key/id mismatch", ErrIncomplete)
		}
		number, err := requiredID(event["number"], "event.number")
		if err != nil {
			return nil, nil, nil, err
		}
		if seenNumbers[number] {
			return nil, nil, nil, fmt.Errorf("%w: duplicate event number %s", ErrIncomplete, number)
		}
		seenNumbers[number] = true
		numbers = append(numbers, number)
		items, err := array(event["heats"], "event.heats")
		if err != nil {
			return nil, nil, nil, err
		}
		for _, h := range items {
			heat, err := object(h, "heat")
			if err != nil {
				return nil, nil, nil, err
			}
			heatID, err := requiredID(heat["id"], "heat")
			if err != nil {
				return nil, nil, nil, err
			}
			if _, exists := heatEvents[heatID]; exists {
				return nil, nil, nil, fmt.Errorf("%w: duplicate heat ID %s", ErrIncomplete, heatID)
			}
			heatEvents[heatID] = id
			heats = append(heats, heatID)
		}
	}
	if len(numbers) == 0 {
		return nil, nil, nil, fmt.Errorf("%w: no events", ErrIncomplete)
	}
	sort.Slice(numbers, func(i, j int) bool { a, _ := strconv.Atoi(numbers[i]); b, _ := strconv.Atoi(numbers[j]); return a < b })
	sort.Slice(heats, func(i, j int) bool { a, _ := strconv.Atoi(heats[i]); b, _ := strconv.Atoi(heats[j]); return a < b })
	return numbers, heats, heatEvents, nil
}

func detailIDs(raw json.RawMessage, path string) ([]string, error) {
	list, err := array(raw, path)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0, len(list))
	seen := map[string]bool{}
	for _, item := range list {
		obj, err := object(item, path+" item")
		if err != nil {
			return nil, err
		}
		id, err := requiredID(obj["id"], path)
		if err != nil {
			return nil, err
		}
		if seen[id] {
			return nil, fmt.Errorf("%w: duplicate detail ID %s", ErrIncomplete, id)
		}
		seen[id] = true
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { a, _ := strconv.Atoi(ids[i]); b, _ := strconv.Atoi(ids[j]); return a < b })
	return ids, nil
}

// semanticJSON strips only top-level lastupdate (it changes without meet data).
// JSON object keys are ordered deterministically by encoding/json; array order
// remains significant to avoid hiding changed seed/relay positions.
func semanticJSON(raw json.RawMessage) ([]byte, error) {
	var value any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&value); err != nil {
		return nil, err
	}
	if root, ok := value.(map[string]any); ok {
		delete(root, "lastupdate")
	}
	return marshalNoHTML(value)
}

func sameSemantic(a, b json.RawMessage) bool {
	x, e1 := semanticJSON(a)
	y, e2 := semanticJSON(b)
	return e1 == nil && e2 == nil && bytes.Equal(x, y)
}

func semanticHash(resources map[string]json.RawMessage) (string, error) {
	paths := make([]string, 0, len(resources))
	for path := range resources {
		paths = append(paths, path)
	}
	sort.Strings(paths)
	h := sha256.New()
	for _, path := range paths {
		semantic, err := semanticJSON(resources[path])
		if err != nil {
			return "", err
		}
		_, _ = h.Write([]byte(path))
		_, _ = h.Write([]byte{0})
		_, _ = h.Write(semantic)
		_, _ = h.Write([]byte{0})
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// Deprecated: kept only for legacy caller/test compatibility. Collect does
// NOT call this function. The backend now resolves or leaves ambiguous heat
// assignments unassigned using all available source evidence.
func validateHeatAssignments(resources map[string]json.RawMessage) error {
	listing, err := object(resources["/events"], "/events")
	if err != nil {
		return err
	}
	numbers := make(map[string]string)
	for eventID, raw := range listing {
		if !numericID.MatchString(eventID) {
			continue
		}
		event, err := object(raw, "event")
		if err != nil {
			return err
		}
		number, err := requiredID(event["number"], "event number")
		if err != nil {
			return err
		}
		numbers[eventID] = number
	}
	seen := make(map[string]string)
	for path, raw := range resources {
		if !strings.HasPrefix(path, "/heats/byid/") {
			continue
		}
		heat, err := object(raw, path)
		if err != nil {
			return err
		}
		heatID, err := requiredID(heat["id"], "heat")
		if err != nil {
			return err
		}
		eventID, err := requiredID(heat["eventid"], "heat event")
		if err != nil {
			return err
		}
		for _, kind := range []string{"entries", "results"} {
			rawList, ok := heat[kind]
			if !ok {
				continue
			}
			entries, err := array(rawList, path+"."+kind)
			if err != nil {
				return err
			}
			for _, item := range entries {
				entry, err := object(item, path+"."+kind)
				if err != nil {
					return err
				}
				entryID, err := requiredID(entry["id"], "entry")
				if err != nil {
					return err
				}
				key := eventID + "/" + entryID
				if previous := seen[key]; previous != "" && previous != heatID {
					if number := numbers[eventID]; number != "" {
						return &SourceHeatConflict{EventNumber: number}
					}
					return fmt.Errorf("%w: heat assigned to unknown event", ErrIncomplete)
				}
				seen[key] = heatID
			}
		}
	}
	return nil
}

func Collect(ctx context.Context, base string, expected MeetIdentity) (map[string]json.RawMessage, string, error) {
	if normalizeText(expected.Name) == "" {
		return nil, "", fmt.Errorf("%w: expected meet identity required", ErrIncomplete)
	}
	f, err := newFetcher(base)
	if err != nil {
		return nil, "", err
	}
	defer f.client.CloseIdleConnections()
	resources := make(map[string]json.RawMessage)
	for _, path := range basePaths {
		data, err := f.get(ctx, path)
		if err != nil {
			return nil, "", err
		}
		resources[path] = data
	}
	initial, err := fromGlobalsAndSessions(resources["/globals"], resources["/events/bysession"])
	if err != nil {
		return nil, "", err
	}
	if !expectedMatches(expected, initial) {
		return nil, "", fmt.Errorf("%w: identity differs from selected meet", ErrMeetChanged)
	}
	numbers, heatIDs, heatEvents, err := enumerateEvents(resources["/events"])
	if err != nil {
		return nil, "", err
	}
	eventObjects, _ := object(resources["/events"], "/events")
	numberEvents := make(map[string]string, len(numbers))
	for eventID, raw := range eventObjects {
		if !numericID.MatchString(eventID) {
			continue
		}
		obj, _ := object(raw, "event")
		numberEvents[str(obj["number"])] = eventID
	}
	scoreIDs, err := detailIDs(resources["/pointscores"], "/pointscores")
	if err != nil {
		return nil, "", err
	}
	recordIDs, err := detailIDs(resources["/records"], "/records")
	if err != nil {
		return nil, "", err
	}
	paths := make([]string, 0, len(numbers)*2+len(heatIDs)+len(scoreIDs)+len(recordIDs))
	for _, n := range numbers {
		paths = append(paths, "/entries/"+n, "/results/"+n)
	}
	for _, h := range heatIDs {
		paths = append(paths, "/heats/byid/"+h)
	}
	for _, id := range scoreIDs {
		paths = append(paths, "/pointscores/"+id)
	}
	for _, id := range recordIDs {
		paths = append(paths, "/records/"+id)
	}
	// Sequential requests: prevent flooding the single-threaded Meet Manager API.
	for _, path := range paths {
		data, err := f.get(ctx, path)
		if err != nil {
			// An interrupted GET during a database switch can otherwise be mistaken
			// for a transient 404. Distinguish it for the pairing UI when possible.
			if ctx.Err() == nil {
				newGlobal, ge := f.get(ctx, "/globals")
				newSessions, se := f.get(ctx, "/events/bysession")
				if ge == nil && se == nil {
					current, ie := fromGlobalsAndSessions(newGlobal, newSessions)
					if ie != nil {
						return nil, "", fmt.Errorf("%w: cannot confirm source identity after interrupted GET %s", ErrIncomplete, path)
					}
					if !identityEqual(initial, current) {
						return nil, "", fmt.Errorf("%w: source switched during failed GET %s", ErrMeetChanged, path)
					}
				}
			}
			return nil, "", err
		}
		if strings.HasPrefix(path, "/heats/byid/") {
			obj, err := object(data, path)
			if err != nil || str(obj["id"]) != strings.TrimPrefix(path, "/heats/byid/") ||
				str(obj["eventid"]) != heatEvents[str(obj["id"])] {
				return nil, "", fmt.Errorf("%w: heat/event ID mismatch at %s", ErrIncomplete, path)
			}
		} else if strings.HasPrefix(path, "/entries/") || strings.HasPrefix(path, "/results/") {
			obj, err := object(data, path)
			num := path[strings.LastIndex(path, "/")+1:]
			if err != nil || str(obj["id"]) != numberEvents[num] {
				return nil, "", fmt.Errorf("%w: event identity mismatch at %s", ErrIncomplete, path)
			}
		} else {
			obj, err := object(data, path)
			if err != nil || str(obj["id"]) != path[strings.LastIndex(path, "/")+1:] {
				return nil, "", fmt.Errorf("%w: detail ID mismatch at %s", ErrIncomplete, path)
			}
		}
		resources[path] = data
	}
	// Always recheck the complete parent programme and active competition after
	// fetching every child.  The follow-up reads count toward the 21 MiB cap.
	endGlobals, err := f.get(ctx, "/globals")
	if err != nil {
		return nil, "", err
	}
	endSessions, err := f.get(ctx, "/events/bysession")
	if err != nil {
		return nil, "", err
	}
	endEvents, err := f.get(ctx, "/events")
	if err != nil {
		return nil, "", err
	}
	final, err := fromGlobalsAndSessions(endGlobals, endSessions)
	if err != nil {
		return nil, "", fmt.Errorf("%w: final identity unreadable: %v", ErrIncomplete, err)
	}
	if !identityEqual(initial, final) {
		return nil, "", fmt.Errorf("%w: stable identity changed during collection", ErrMeetChanged)
	}
	// Changes outside the public projection (contact details, licenses,
	// birthdays below year precision, volatile metadata) must not invalidate
	// the snapshot or trigger a redundant upload.
	before, err := projectResources(resources)
	if err != nil {
		return nil, "", err
	}
	globalFinal, err := projectResource("/globals", endGlobals)
	if err != nil {
		return nil, "", err
	}
	eventsFinal, err := projectResource("/events", endEvents)
	if err != nil {
		return nil, "", err
	}
	sessionsFinal, err := projectResource("/events/bysession", endSessions)
	if err != nil {
		return nil, "", err
	}
	if !sameSemantic(before["/globals"], globalFinal) ||
		!sameSemantic(before["/events"], eventsFinal) ||
		!sameSemantic(before["/events/bysession"], sessionsFinal) {
		return nil, "", fmt.Errorf("%w: schedule or programme changed during collection; retry", ErrIncomplete)
	}
	// Do not reject an entry repeated across different heats: Meet Manager may
	// expose both its old and newly seeded assignment. Keep all sanitized source
	// evidence so the backend can resolve it or leave the heat unassigned.
	hash, err := semanticHash(before)
	if err != nil {
		return nil, "", fmt.Errorf("%w: hashing failed: %v", ErrIncomplete, err)
	}
	return before, hash, nil
}

func sortedDateSet(dates []string) []string {
	set := map[string]bool{}
	for _, day := range dates {
		set[day] = true
	}
	result := make([]string, 0, len(set))
	for day := range set {
		result = append(result, day)
	}
	sort.Strings(result)
	return result
}

func datesOverlap(a, b []string) bool {
	seen := make(map[string]bool, len(a))
	for _, d := range a {
		if d != "" {
			seen[d] = true
		}
	}
	for _, d := range b {
		if d != "" && seen[d] {
			return true
		}
	}
	return false
}

// FetchCatalog accepts the public SwimTab catalog envelope or a bare array.
// Public catalog URLs require HTTPS; local HTTP is permitted for development.
func FetchCatalog(ctx context.Context, catalogURL string) ([]CatalogEntry, error) {
	u, err := url.Parse(catalogURL)
	if err != nil || u == nil || u.User != nil || u.Host == "" || u.Fragment != "" ||
		(u.Scheme != "https" && u.Scheme != "http") {
		return nil, fmt.Errorf("invalid catalog URL")
	}
	if u.Scheme == "http" {
		if _, err := safeSourceURL(u.Scheme + "://" + u.Host); err != nil {
			return nil, fmt.Errorf("public catalog requires HTTPS")
		}
	}
	client := &http.Client{Timeout: requestTimeout,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	defer client.CloseIdleConnections()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, catalogURL, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("catalog HTTP %d", resp.StatusCode)
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, collectionLimit+1))
	if err != nil || len(data) > collectionLimit || !json.Valid(data) {
		return nil, fmt.Errorf("invalid or oversized catalog: %v", err)
	}
	var entries []CatalogEntry
	var envelope struct {
		SchemaVersion int            `json:"schemaVersion"`
		Competitions  []CatalogEntry `json:"competitions"`
	}
	if len(data) != 0 && data[0] == '[' {
		err = json.Unmarshal(data, &entries)
	} else {
		err = json.Unmarshal(data, &envelope)
		if err == nil && envelope.SchemaVersion != 1 {
			err = fmt.Errorf("unsupported catalog schemaVersion")
		}
		entries = envelope.Competitions
	}
	if err != nil || entries == nil {
		return nil, fmt.Errorf("invalid catalog entries: %v", err)
	}
	for _, e := range entries {
		if e.ID == "" || e.Title == "" || e.Year < 1 || e.SessionDates == nil {
			return nil, fmt.Errorf("catalog contains incomplete competition")
		}
	}
	return entries, nil
}

// MatchCatalog offers only equal normalized titles with overlapping session
// dates. The UI must ask for manual selection when there are none or several.
func MatchCatalog(identity MeetIdentity, entries []CatalogEntry) []CatalogEntry {
	if normalizeText(identity.Name) == "" || len(identity.Dates) == 0 {
		return nil
	}
	result := make([]CatalogEntry, 0, 1)
	for _, item := range entries {
		if normalizeText(item.Title) == normalizeText(identity.Name) &&
			datesOverlap(identity.Dates, item.SessionDates) {
			result = append(result, item)
		}
	}
	return result
}
