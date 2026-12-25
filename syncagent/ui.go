package main

import (
	"context"
	"crypto/rand"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"time"
)

//go:embed agent_ui.html
var agentHTML string

type agentDeps struct {
	inspect              func(context.Context, string) (MeetIdentity, error)
	catalog              func(context.Context) ([]CatalogEntry, error)
	match                func(MeetIdentity, []CatalogEntry) []CatalogEntry
	collect              func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error)
	send                 func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error)
	interval, maxBackoff time.Duration
}

type publicMeet struct {
	Name   string
	City   string
	Number string
	Dates  []string
}
type publicEntry struct {
	ID           string
	Title        string
	Year         int
	SessionDates []string
}
type publicState struct {
	Source      string
	Meet        *publicMeet
	Catalog     []publicEntry
	Matches     []string
	Selected    string
	Phase       string
	Message     string
	LastSuccess string
	Revision    string
	Sent        int
	Panel       string
}

type agent struct {
	mu       sync.Mutex
	deps     agentDeps
	csrf     string
	exit     func()
	state    publicState
	identity MeetIdentity
	cancel   context.CancelFunc
}

func newAgent(source string, deps agentDeps, exit func()) (*agent, error) {
	var secret [32]byte
	if _, err := rand.Read(secret[:]); err != nil {
		return nil, err
	}
	if deps.interval <= 0 {
		deps.interval = syncInterval
	}
	if deps.maxBackoff < deps.interval {
		deps.maxBackoff = maxBackoff
	}
	return &agent{deps: deps, csrf: hex.EncodeToString(secret[:]), exit: exit,
		state: publicState{Source: source, Phase: "idle", Message: "Обнаружьте соревнование в Live Info.", Panel: panelURL}}, nil
}

func (a *agent) snapshot() publicState {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.state // slices are replaced, never mutated in place
}

func (a *agent) activeLocked() bool {
	return a.cancel != nil
}
func (a *agent) detect(ctx context.Context, source string) error {
	base, err := validateBase(source)
	if err != nil {
		return err
	}
	a.mu.Lock()
	if a.activeLocked() || a.state.Phase == "detecting" {
		a.mu.Unlock()
		return errors.New("Сначала остановите синхронизацию.")
	}
	a.identity = MeetIdentity{}
	a.state.Source = base
	a.state.Meet = nil
	a.state.Catalog = nil
	a.state.Matches = nil
	a.state.Selected = ""
	a.state.LastSuccess = ""
	a.state.Revision = ""
	a.state.Sent = 0
	a.state.Phase = "detecting"
	a.state.Message = "Проверяем Live Info и каталог..."
	a.mu.Unlock()
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	identity, err := a.deps.inspect(ctx, base)
	if err != nil || strings.TrimSpace(identity.Name) == "" {
		a.mu.Lock()
		a.state.Phase = "idle"
		a.state.Message = "Не удалось обнаружить соревнование. Проверьте адрес и открытое соревнование в Meet Manager."
		a.mu.Unlock()
		return errors.New("Не удалось обнаружить соревнование.")
	}
	entries, err := a.deps.catalog(ctx)
	if err != nil {
		a.mu.Lock()
		a.state.Meet = &publicMeet{Name: identity.Name, City: identity.City, Number: identity.Number, Dates: identity.Dates}
		a.state.Phase = "idle"
		a.state.Message = "Соревнование обнаружено, но каталог недоступен. Повторите обнаружение."
		a.mu.Unlock()
		return errors.New("Не удалось загрузить каталог.")
	}
	matches := a.deps.match(identity, entries)
	catalog := make([]publicEntry, 0, len(entries))
	for _, entry := range entries {
		catalog = append(catalog, publicEntry{ID: entry.ID, Title: entry.Title, Year: entry.Year, SessionDates: entry.SessionDates})
	}
	matchIDs := make([]string, 0, len(matches))
	for _, entry := range matches {
		matchIDs = append(matchIDs, entry.ID)
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	a.identity = identity
	a.state.Meet = &publicMeet{Name: identity.Name, City: identity.City, Number: identity.Number, Dates: identity.Dates}
	a.state.Catalog = catalog
	a.state.Matches = matchIDs
	a.state.Phase = "ready"
	a.state.Message = "Выберите публикацию и введите ключ из панели."
	if len(matches) == 1 {
		a.state.Selected = matches[0].ID
		a.state.Message = "Найдено одно совпадение. Проверьте публикацию перед запуском."
	}
	return nil
}

var tokenPattern = regexp.MustCompile("^[A-Za-z0-9_-]{43}$")

func (a *agent) start(publicationID, token string) error {
	token = strings.TrimSpace(token)
	if !tokenPattern.MatchString(token) {
		return errors.New("Введите ключ Live Info из панели SwimTab (43 символа).")
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.activeLocked() || a.state.Phase == "detecting" {
		return errors.New("Синхронизация уже запущена или выполняется обнаружение.")
	}
	if a.identity.Name == "" || len(a.state.Catalog) == 0 {
		return errors.New("Сначала обнаружьте соревнование и загрузите каталог.")
	}
	found := false
	for _, entry := range a.state.Catalog {
		if entry.ID == publicationID {
			found = true
			break
		}
	}
	if !found {
		return errors.New("Выберите публикацию из каталога.")
	}
	// Never carry success metadata from a different target into a new run.
	if a.state.Selected != publicationID {
		a.state.LastSuccess = ""
		a.state.Revision = ""
		a.state.Sent = 0
	}
	a.state.Selected = publicationID
	a.state.Phase = "running"
	a.state.Message = "Получаем первый снимок Live Info..."
	ctx, cancel := context.WithCancel(context.Background())
	a.cancel = cancel
	go a.syncLoop(ctx, a.state.Source, a.identity, publicationID, token)
	return nil
}

func (a *agent) stop() {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.cancel != nil {
		a.state.Phase = "stopping"
		a.state.Message = "Останавливаем синхронизацию..."
		a.cancel()
	}
}

func (a *agent) setProgress(phase, message string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.state.Phase != "stopping" {
		a.state.Phase = phase
		a.state.Message = message
	}
}

func (a *agent) syncLoop(ctx context.Context, source string, expected MeetIdentity, publicationID, token string) {
	defer func() {
		a.mu.Lock()
		defer a.mu.Unlock()
		if a.state.Phase == "stopping" || ctx.Err() != nil {
			a.state.Phase = "ready"
			a.state.Message = "Синхронизация остановлена. Последняя публикация сохранена."
		}
		a.cancel()
		a.cancel = nil
	}()
	lastHash := ""
	haveSuccess := false
	delay := a.deps.interval
	for {
		if ctx.Err() != nil {
			return
		}
		collectCtx, cancel := context.WithTimeout(ctx, 60*time.Second)
		resources, hash, err := a.deps.collect(collectCtx, source, expected)
		cancel()
		if ctx.Err() != nil {
			return
		}
		if errors.Is(err, ErrMeetChanged) {
			a.mu.Lock()
			if a.state.Phase != "stopping" {
				a.identity = MeetIdentity{}
				a.state.Phase = "idle"
				a.state.Message = "В Meet Manager открыто другое соревнование. Отправка остановлена. Выполните обнаружение заново."
				a.state.Meet = nil
				a.state.Catalog = nil
				a.state.Matches = nil
				a.state.Selected = ""
			}
			a.mu.Unlock()
			return
		}
		if err != nil {
			a.setProgress("retry", "Live Info временно недоступен или снимок неполный. Повторим получение данных.")
		} else if haveSuccess && hash != "" && hash == lastHash {
			delay = a.deps.interval
			a.setProgress("running", "Данные не изменились. Ожидаем обновления.")
		} else {
			receipt, err := a.deps.send(ctx, publicationID, token, resources)
			if ctx.Err() != nil {
				return
			}
			if err == nil {
				lastHash = hash
				haveSuccess = true
				delay = a.deps.interval
				a.mu.Lock()
				if a.state.Phase != "stopping" {
					a.state.Phase = "running"
					a.state.Message = "Данные переданы. Ожидаем обновления."
					a.state.LastSuccess = time.Now().Format(time.RFC3339)
					a.state.Revision = receipt.Revision
					a.state.Sent++
				}
				a.mu.Unlock()
			} else {
				var failure *sendError
				if errors.As(err, &failure) && !failure.retry {
					a.setProgress("ready", failure.message)
					return
				}
				message := "Не удалось передать данные. Повторим попытку."
				if errors.As(err, &failure) {
					message = failure.message + " Повторим попытку."
				}
				a.setProgress("retry", message)
			}
		}
		timer := time.NewTimer(delay)
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-timer.C:
		}
		if a.snapshot().Phase == "retry" {
			delay *= 2
			if delay > a.deps.maxBackoff {
				delay = a.deps.maxBackoff
			}
		}
	}
}

func decodeBody(w http.ResponseWriter, r *http.Request, target any) error {
	r.Body = http.MaxBytesReader(w, r.Body, 32<<10)
	defer r.Body.Close()
	dec := json.NewDecoder(r.Body)
	dec.DisallowUnknownFields()
	if err := dec.Decode(target); err != nil {
		return errors.New("Неверный формат запроса.")
	}
	if err := dec.Decode(new(any)); err != io.EOF {
		return errors.New("Неверный формат запроса.")
	}
	return nil
}

func jsonResponse(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func (a *agent) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; script-src 'nonce-"+a.csrf+"'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
	origin := "http://" + uiAddress
	if r.Host != uiAddress || (r.Header.Get("Origin") != "" && r.Header.Get("Origin") != origin) || r.Header.Get("Sec-Fetch-Site") == "cross-site" {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	if r.Method == http.MethodGet {
		switch r.URL.Path {
		case "/":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = io.WriteString(w, strings.ReplaceAll(agentHTML, "__CSRF__", a.csrf))
		case "/state":
			jsonResponse(w, 200, a.snapshot())
		case "/health":
			jsonResponse(w, 200, map[string]string{"agent": "swimtab-live-info-v1"})
		default:
			http.NotFound(w, r)
		}
		return
	}
	if r.Method != http.MethodPost {
		http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if r.Header.Get("Origin") != origin || r.Header.Get("X-CSRF-Token") != a.csrf || !strings.EqualFold(strings.TrimSpace(strings.Split(r.Header.Get("Content-Type"), ";")[0]), "application/json") {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	var err error
	switch r.URL.Path {
	case "/detect":
		var body struct{ Source string }
		if err = decodeBody(w, r, &body); err == nil {
			err = a.detect(r.Context(), body.Source)
		}
	case "/start":
		var body struct{ PublicationID, Token string }
		if err = decodeBody(w, r, &body); err == nil {
			err = a.start(body.PublicationID, body.Token)
		}
	case "/stop":
		a.stop()
	case "/exit":
		a.stop()
		jsonResponse(w, 200, map[string]bool{"ok": true})
		if a.exit != nil {
			a.exit()
		}
		return
	default:
		http.NotFound(w, r)
		return
	}
	if err != nil {
		jsonResponse(w, 400, map[string]string{"error": err.Error()})
		return
	}
	jsonResponse(w, 200, a.snapshot())
}
