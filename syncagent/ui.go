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
	inspect func(context.Context, string) (MeetIdentity, error)
	catalog func(context.Context) ([]CatalogEntry, error)
	match   func(MeetIdentity, []CatalogEntry) []CatalogEntry
	collect func(context.Context, string, MeetIdentity) (map[string]json.RawMessage, string, error)
	// preflight reads and validates a complete snapshot; it never sends data.
	preflight            func(context.Context, string, MeetIdentity) error
	previewConnect       func(context.Context, string, string) (connectReceipt, error)
	claimConnect         func(context.Context, string, string, bool) (connectReceipt, error)
	send                 func(context.Context, string, string, map[string]json.RawMessage) (sendReceipt, error)
	heartbeat            func(context.Context, string, string) (sendReceipt, error)
	heartbeatInterval    time.Duration
	store                pairingStore
	globalStore          globalKeyStore
	checkGlobalKey       func(context.Context, string) error
	startup              func(bool) error
	startupOn            bool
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
	Source              string
	Meet                *publicMeet
	Catalog             []publicEntry
	Matches             []string
	Selected            string
	Phase               string
	Message             string
	ErrorCode           int
	RunMeet             string
	RunPublication      string
	SourceVerified      bool
	SourceReady         bool
	LastContact         string
	LastSuccess         string
	Revision            string
	Sent                int
	Panel               string
	RememberAvailable   bool
	SavedPublication    string
	SavedUsable         bool
	ResumeEnabled       bool
	StartupAvailable    bool
	StartupEnabled      bool
	ConfigError         string
	PendingPublication  string
	PendingName         string
	PendingReplace      bool
	PendingMatches      bool
	Connecting          bool
	GlobalKeyConfigured bool
	GlobalKeyAvailable  bool
	GlobalKeyChecking   bool
	Updating            bool
}

type agent struct {
	mu               sync.Mutex
	deps             agentDeps
	csrf             string
	exit             func()
	state            publicState
	identity         MeetIdentity
	cancel           context.CancelFunc
	saved            *pairing
	global           *globalCredential
	runGlobal        bool
	updating         bool
	pendingTicket    string
	pendingConnected bool
	pendingReusable  bool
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
	if deps.heartbeatInterval <= 0 {
		deps.heartbeatInterval = 30 * time.Second
	}
	a := &agent{deps: deps, csrf: hex.EncodeToString(secret[:]), exit: exit,
		state: publicState{Source: source, Phase: "idle", Message: "Обнаружьте соревнование в Live Info.", Panel: panelURL, RememberAvailable: deps.store != nil, StartupAvailable: deps.startup != nil, StartupEnabled: deps.startupOn}}
	a.state.GlobalKeyAvailable = deps.globalStore != nil && deps.checkGlobalKey != nil
	if deps.globalStore != nil {
		g, err := deps.globalStore.Load()
		if err != nil {
			a.state.ConfigError = "Не удалось прочитать общий ключ. Проверьте системные параметры."
		} else if g != nil && g.valid() {
			a.global = g
			a.state.GlobalKeyConfigured = true
		}
	}
	if deps.store != nil {
		p, err := deps.store.Load()
		if err != nil {
			a.state.ConfigError = "Сохранённое подключение не удалось прочитать. Настройте его заново."
		} else if p != nil && p.valid() {
			a.saved = p
			a.state.Source = p.Source
			a.updateSavedLocked()
		}
	}
	return a, nil
}

func (a *agent) updateSavedLocked() {
	a.state.SavedPublication = ""
	a.state.SavedUsable = false
	a.state.ResumeEnabled = false
	if a.saved != nil {
		a.state.SavedPublication = a.saved.PublicationID
		credentialOK := a.saved.GlobalID == "" || (a.global != nil && a.global.ID == a.saved.GlobalID)
		a.state.ResumeEnabled = a.saved.Resume && credentialOK
		a.state.SavedUsable = credentialOK && a.saved.valid() && a.saved.Source == a.state.Source && identityEqual(a.saved.Identity, a.identity)
	}
}

var globalIDPattern = regexp.MustCompile("^[a-f0-9]{64}$")

// Changing system credentials never starts publication or modifies a legacy
// pairing. A new random credential ID invalidates old global resume consent.
func (a *agent) setGlobalKey(ctx context.Context, token string) error {
	token = strings.TrimSpace(token)
	a.mu.Lock()
	if a.updating || a.activeLocked() || a.state.Connecting || a.state.Phase == "detecting" || a.state.GlobalKeyChecking {
		a.mu.Unlock()
		return errors.New("Сначала завершите текущее действие или остановите синхронизацию.")
	}
	if !a.state.GlobalKeyAvailable {
		a.mu.Unlock()
		return errors.New("Сохранение общего ключа недоступно.")
	}
	if token == "" {
		defer a.mu.Unlock()
		if err := a.deps.globalStore.Clear(); err != nil {
			return errors.New("Не удалось удалить общий ключ.")
		}
		a.global = nil
		a.state.GlobalKeyConfigured = false
		a.updateSavedLocked()
		return nil
	}
	if !tokenPattern.MatchString(token) {
		a.mu.Unlock()
		return errors.New("Введите общий ключ SwimTab (43 символа).")
	}
	a.state.GlobalKeyChecking = true
	a.mu.Unlock()
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	err := a.deps.checkGlobalKey(ctx, token)
	a.mu.Lock()
	defer a.mu.Unlock()
	a.state.GlobalKeyChecking = false
	if err != nil || ctx.Err() != nil {
		return errors.New("Не удалось подтвердить общий ключ. Прежний ключ не изменён.")
	}
	if a.global != nil && a.global.Token == token {
		return nil
	}
	var id [32]byte
	if _, err := rand.Read(id[:]); err != nil {
		return errors.New("Не удалось подготовить сохранение общего ключа.")
	}
	g := globalCredential{Token: token, ID: hex.EncodeToString(id[:])}
	if err := a.deps.globalStore.Save(g); err != nil {
		return errors.New("Не удалось сохранить общий ключ. Прежний ключ не изменён.")
	}
	a.global = &g
	a.state.GlobalKeyConfigured = true
	a.updateSavedLocked()
	return nil
}

func (a *agent) uniqueGlobalTargetLocked(publicationID string) bool {
	return publicationID != "" && a.globalTargetLocked() == publicationID
}

func (a *agent) globalTargetLocked() string {
	target := ""
	matches := 0
	for _, entry := range a.state.Catalog {
		if normalizeText(entry.Title) == normalizeText(a.identity.Name) &&
			datesOverlap(entry.SessionDates, a.identity.Dates) {
			matches++
			target = entry.ID
		}
	}
	if matches != 1 {
		return ""
	}
	return target
}

// Invalidate automatic resume before changing a binding, or explicitly stopping.
// If an update fails, removing the file is a safer fallback.
func (a *agent) disarmLocked() error {
	if a.saved == nil || !a.saved.Resume {
		return nil
	}
	p := *a.saved
	p.Resume = false
	if err := a.deps.store.Save(p); err != nil {
		if clearErr := a.deps.store.Clear(); clearErr != nil {
			a.state.ConfigError = "Не удалось отключить сохранённое автоподключение на диске. Удалите сохранённую привязку."
			return errors.New(a.state.ConfigError)
		}
		a.saved = nil
		a.state.ConfigError = "Сохранённое подключение удалено из-за ошибки записи."
	} else {
		a.saved = &p
	}
	a.updateSavedLocked()
	return nil
}

func (a *agent) rememberLocked(p pairing) error {
	if err := a.deps.store.Save(p); err != nil {
		a.state.ConfigError = "Не удалось сохранить подключение."
		return errors.New(a.state.ConfigError)
	}
	a.saved = &p
	a.state.ConfigError = ""
	a.updateSavedLocked()
	return nil
}

func (a *agent) forget() error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.updating || a.activeLocked() || a.state.Phase == "detecting" || a.state.Connecting || a.state.GlobalKeyChecking {
		return errors.New("Сначала остановите синхронизацию.")
	}
	if a.deps.store == nil {
		return errors.New("Сохранение недоступно.")
	}
	if err := a.deps.store.Clear(); err != nil {
		return errors.New("Не удалось удалить сохранённое подключение.")
	}
	a.saved = nil
	a.state.ConfigError = ""
	a.updateSavedLocked()
	return nil
}

func (a *agent) loginStartup(enabled bool) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.updating {
		return errors.New("Выполняется обновление SwimTab Sync.")
	}
	if a.deps.startup == nil {
		return errors.New("Автозапуск недоступен.")
	}
	if err := a.deps.startup(enabled); err != nil {
		return errors.New("Не удалось изменить автозапуск Windows.")
	}
	a.state.StartupEnabled = enabled
	return nil
}

func (a *agent) snapshot() publicState {
	a.mu.Lock()
	defer a.mu.Unlock()
	state := a.state
	state.Updating = a.updating
	return state // slices are replaced, never mutated in place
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
	if a.updating || a.activeLocked() || a.state.Phase == "detecting" || a.state.Connecting || a.state.GlobalKeyChecking {
		a.mu.Unlock()
		return errors.New("Сначала остановите синхронизацию.")
	}
	if a.saved != nil && a.saved.Source != base {
		if err := a.disarmLocked(); err != nil {
			a.mu.Unlock()
			return err
		}
	}
	a.identity = MeetIdentity{}
	a.state.Source = base
	a.state.Meet = nil
	a.state.Catalog = nil
	a.state.Matches = nil
	a.state.Selected = ""
	a.state.RunMeet = ""
	a.state.RunPublication = ""
	a.state.SourceVerified = false
	a.state.SourceReady = false
	a.state.PendingMatches = false
	a.state.ErrorCode = 0
	a.state.LastContact = ""
	a.state.LastSuccess = ""
	a.state.Revision = ""
	a.state.Sent = 0
	a.updateSavedLocked()
	a.state.Phase = "detecting"
	a.state.Message = "Проверяем Live Info и каталог..."
	a.mu.Unlock()
	ctx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	identity, err := a.deps.inspect(ctx, base)
	if err != nil || strings.TrimSpace(identity.Name) == "" {
		a.mu.Lock()
		a.state.Phase = "unavailable"
		a.state.Message = "Live Info пока не отвечает корректно. Включите Live Info в Meet Manager и нажмите «Проверить снова»."
		a.mu.Unlock()
		return errors.New("Не удалось прочитать соревнование из Live Info. Проверьте Meet Manager и повторите проверку.")
	}
	entries, err := a.deps.catalog(ctx)
	if err != nil {
		a.mu.Lock()
		a.state.Meet = &publicMeet{Name: identity.Name, City: identity.City, Number: identity.Number, Dates: identity.Dates}
		a.state.Phase = "unavailable"
		a.state.Message = "Live Info работает, но список публикаций SwimTab недоступен. Проверьте интернет и нажмите «Проверить снова»."
		a.mu.Unlock()
		return errors.New("Не удалось загрузить каталог.")
	}
	var preflightErr error
	if a.deps.preflight != nil {
		preflightErr = a.deps.preflight(ctx, base, identity)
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
	// An unrelated open meet is not permission to send using the old key.
	// Preserve its saved authorization so returning to that meet can resume.
	a.state.SourceVerified = true
	a.state.SourceReady = preflightErr == nil
	a.state.Meet = &publicMeet{Name: identity.Name, City: identity.City, Number: identity.Number, Dates: identity.Dates}
	a.state.Catalog = catalog
	a.state.Matches = matchIDs
	a.updateSavedLocked()
	a.state.Phase = "ready"
	a.state.Message = "Live Info проверен. Выберите публикацию и запустите синхронизацию."
	if len(matches) == 1 {
		a.state.Selected = matches[0].ID
		a.state.Message = "Найдено одно совпадение. Проверьте публикацию перед запуском."
	}
	if a.state.SavedUsable {
		for _, entry := range catalog {
			if entry.ID == a.saved.PublicationID {
				a.state.Selected = entry.ID
				a.state.Message = "Найдена сохранённая привязка. Проверьте её и нажмите «Запустить синхронизацию»."
				break
			}
		}
	}
	a.updatePendingLocked()
	if preflightErr != nil {
		a.state.Phase = "blocked"
		var conflict *SourceHeatConflict
		if errors.As(preflightErr, &conflict) {
			a.state.Message = "Live Info включён, соревнование найдено, но данные заплывов противоречат друг другу (дистанция №" + conflict.EventNumber + "). Ничего не отправлено. Проверьте заплывы в Meet Manager, перезапустите Live Info и нажмите «Проверить снова»."
		} else if errors.Is(preflightErr, ErrMeetChanged) {
			a.state.SourceVerified = false
			a.state.PendingMatches = false
			a.state.Message = "Во время проверки изменилось открытое соревнование. Убедитесь, что выбрано нужное, и нажмите «Проверить снова»."
		} else {
			a.state.Message = "Соревнование найдено, но Live Info пока не отдаёт полный согласованный набор данных. Ничего не отправлено. Нажмите «Проверить снова»."
		}
	}
	return nil
}

var tokenPattern = regexp.MustCompile("^[A-Za-z0-9_-]{43}$")

func (a *agent) start(publicationID, token string) error {
	return a.startWithOptions(publicationID, token, false, false)
}

func (a *agent) startWithOptions(publicationID, token string, remember, resume bool) error {
	token = strings.TrimSpace(token)
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.startLocked(publicationID, token, remember, resume)
}

func (a *agent) startLocked(publicationID, token string, remember, resume bool) error {
	if a.updating || a.activeLocked() || a.state.Phase == "detecting" || a.state.Connecting || a.state.GlobalKeyChecking {
		return errors.New("Синхронизация уже запущена или выполняется обнаружение.")
	}
	if a.identity.Name == "" || len(a.state.Catalog) == 0 || !a.state.SourceVerified {
		return errors.New("Сначала проверьте Live Info и выберите публикацию.")
	}
	if !a.state.SourceReady {
		return errors.New("Проверка данных Live Info не пройдена. Устраните проблему и нажмите «Проверить снова».")
	}
	targetTitle := ""
	found := false
	for _, entry := range a.state.Catalog {
		if entry.ID == publicationID {
			found = true
			targetTitle = entry.Title
			break
		}
	}
	if !found {
		return errors.New("Выберите публикацию из каталога.")
	}
	globalID := ""
	if a.global != nil && (token == "" || token == a.global.Token) {
		if !a.uniqueGlobalTargetLocked(publicationID) {
			return errors.New("Для общего ключа нужно единственное совпадение названия и дат в каталоге. Уточните публикацию или используйте индивидуальный ключ.")
		}
		token = a.global.Token
		globalID = a.global.ID
	} else if token == "" && a.saved != nil && a.saved.GlobalID == "" && a.state.SavedUsable && a.saved.PublicationID == publicationID {
		token = a.saved.Token
	}
	if !tokenPattern.MatchString(token) {
		return errors.New("Введите ключ Live Info из панели SwimTab (43 символа).")
	}
	if resume && !remember {
		return errors.New("Для автовозобновления необходимо сохранить подключение.")
	}
	p := pairing{Source: a.state.Source, PublicationID: publicationID, Identity: a.identity, Token: token, GlobalID: globalID, Resume: resume}
	if globalID != "" {
		p.Token = ""
	}
	if remember && (a.deps.store == nil || !p.valid()) {
		return errors.New("Не удалось подтвердить стабильную привязку для сохранения.")
	}
	if err := a.disarmLocked(); err != nil {
		return err
	}
	if !remember && a.saved != nil {
		if err := a.deps.store.Clear(); err != nil {
			return errors.New("Не удалось удалить сохранённое подключение.")
		}
		a.saved = nil
		a.updateSavedLocked()
	}
	// Never carry success metadata from a different target into a new run.
	if a.state.Selected != publicationID {
		a.state.LastSuccess = ""
		a.state.Revision = ""
		a.state.Sent = 0
	}
	a.state.Selected = publicationID
	a.state.RunMeet = a.identity.Name
	a.state.RunPublication = targetTitle
	if a.state.RunPublication == "" {
		a.state.RunPublication = publicationID
	}
	a.state.ErrorCode = 0
	a.state.LastContact = ""
	a.state.Phase = "starting"
	a.state.Message = "Получаем первый снимок Live Info..."
	ctx, cancel := context.WithCancel(context.Background())
	a.cancel = cancel
	a.runGlobal = globalID != ""
	var pending *pairing
	if remember {
		pending = &p
	}
	go a.syncLoop(ctx, a.state.Source, a.identity, publicationID, token, pending, false)
	return nil
}

func (a *agent) stop() {
	_ = a.stopExplicit()
}

func (a *agent) stopExplicit() error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.updating {
		return errors.New("Выполняется обновление SwimTab Sync.")
	}
	if a.state.Connecting {
		return errors.New("Подождите завершения проверки подключения.")
	}
	err := a.disarmLocked()
	a.cancelLocked()
	if !a.activeLocked() && a.state.Phase != "detecting" {
		a.state.Phase = "stopped"
		a.state.Message = "Синхронизация остановлена."
	}
	return err
}

func (a *agent) shutdown() {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.cancelLocked()
}

func (a *agent) cancelLocked() {
	if a.cancel != nil {
		a.state.Phase = "stopping"
		a.state.Message = "Останавливаем синхронизацию..."
		a.cancel()
	}
}

func (a *agent) resumeSaved() {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.updating || a.activeLocked() || a.state.Connecting || a.state.GlobalKeyChecking || a.pendingTicket != "" || a.state.Phase == "detecting" || a.saved == nil || !a.saved.Resume || !a.saved.valid() {
		return
	}
	p := *a.saved
	token := p.Token
	if p.GlobalID != "" {
		// Startup must first discover the real catalog; never resume a global
		// credential from an old publication ID without a unique fresh match.
		if a.global == nil || a.global.ID != p.GlobalID || !watchCanResumeLocked(a) {
			return
		}
		token = a.global.Token
	}
	a.state.Source = p.Source
	a.state.Selected = p.PublicationID
	a.state.RunMeet = p.Identity.Name
	a.state.RunPublication = p.PublicationID
	a.state.SourceVerified = false
	a.state.ErrorCode = 0
	a.state.LastContact = ""
	a.state.Meet = &publicMeet{Name: p.Identity.Name, City: p.Identity.City, Number: p.Identity.Number, Dates: p.Identity.Dates}
	a.state.Catalog = []publicEntry{{ID: p.PublicationID, Title: p.Identity.Name}}
	a.state.Phase = "starting"
	a.state.Message = "Проверяем сохранённое соревнование перед возобновлением."
	ctx, cancel := context.WithCancel(context.Background())
	a.cancel = cancel
	a.runGlobal = p.GlobalID != ""
	go a.syncLoop(ctx, p.Source, p.Identity, p.PublicationID, token, nil, true)
}

func (a *agent) setProgress(phase, message string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.state.Phase != "stopping" {
		a.state.Phase = phase
		a.state.Message = message
	}
}

func (a *agent) syncLoop(ctx context.Context, source string, expected MeetIdentity, publicationID, token string, pending *pairing, verify bool) {
	defer func() {
		a.mu.Lock()
		defer a.mu.Unlock()
		if a.state.Phase == "stopping" || ctx.Err() != nil {
			a.state.Phase = "stopped"
			a.state.Message = "Синхронизация остановлена."
			if a.identity.Name == "" {
				a.state.Meet = nil
				a.state.Catalog = nil
				a.state.Matches = nil
				a.state.Selected = ""
				a.state.SourceVerified = false
				a.updateSavedLocked()
			}
		}
		a.cancel()
		a.cancel = nil
	}()
	lastHash := ""
	haveSuccess := false
	var lastHeartbeat time.Time
	lastRevision := ""
	delay := a.deps.interval
	for {
		if ctx.Err() != nil {
			return
		}
		collectCtx, cancel := context.WithTimeout(ctx, 60*time.Second)
		var resources map[string]json.RawMessage
		var hash string
		var err error
		if verify {
			var actual MeetIdentity
			actual, err = a.deps.inspect(collectCtx, source)
			if err == nil {
				if actual.Fingerprint == "" || !identityEqual(expected, actual) {
					err = ErrMeetChanged
				} else {
					verify = false
					a.mu.Lock()
					if ctx.Err() == nil {
						a.identity = actual
						a.state.SourceVerified = true
						a.state.Meet = &publicMeet{Name: actual.Name, City: actual.City, Number: actual.Number, Dates: actual.Dates}
						a.updateSavedLocked()
					}
					a.mu.Unlock()
				}
			}
		}
		if err == nil {
			resources, hash, err = a.deps.collect(collectCtx, source, expected)
		}
		cancel()
		if ctx.Err() != nil {
			return
		}
		if errors.Is(err, ErrMeetChanged) {
			a.mu.Lock()
			if a.state.Phase != "stopping" {
				// Keep the already authorized pairing. The watcher may resume
				// it if that exact meet returns, never with a new target.
				a.identity = MeetIdentity{}
				a.state.Phase = "failed"
				a.state.Message = "В Meet Manager открыто другое соревнование. Ищем подходящую публикацию."
				a.state.SourceVerified = false
				a.state.SourceReady = false
				a.state.PendingMatches = false
				a.state.Meet = nil
				a.state.Catalog = nil
				a.state.Matches = nil
				a.state.Selected = ""
				a.updateSavedLocked()
			}
			a.mu.Unlock()
			return
		}
		if err != nil {
			var conflict *SourceHeatConflict
			if errors.As(err, &conflict) {
				a.setProgress("retry", conflict.Error())
			} else {
				a.setProgress("retry", "Live Info временно недоступен или снимок неполный. Повторим получение данных.")
			}
		} else if haveSuccess && hash != "" && hash == lastHash {
			if a.deps.heartbeat != nil && time.Since(lastHeartbeat) >= a.deps.heartbeatInterval {
				lastHeartbeat = time.Now()
				receipt, e := a.deps.heartbeat(ctx, publicationID, token)
				if ctx.Err() != nil {
					return
				}
				if e != nil {
					var failure *sendError
					if errors.As(e, &failure) && !failure.retry {
						a.bindingFailed(failure)
						return
					}
					a.setProgress("retry", "Нет подтверждения связи с сервером. Повторим проверку.")
				} else {
					delay = a.deps.interval
					a.mu.Lock()
					if a.state.Phase != "stopping" {
						a.state.LastContact = time.Now().Format(time.RFC3339Nano)
						if !receipt.Published || receipt.Revision != lastRevision {
							haveSuccess = false
							a.state.Phase = "starting"
							a.state.Message = "Публикация на сервере изменилась. Передаём данные заново."
						} else {
							a.state.Phase = "running"
							a.state.SourceReady = true
							a.state.Message = "Данные не изменились. Связь с сервером подтверждена."
						}
					}
					a.mu.Unlock()
				}
			} else if a.snapshot().Phase != "retry" {
				delay = a.deps.interval
				a.setProgress("running", "Данные не изменились. Ожидаем обновления.")
			}
		} else {
			receipt, err := a.deps.send(ctx, publicationID, token, resources)
			if ctx.Err() != nil {
				return
			}
			if err == nil {
				lastHash = hash
				haveSuccess = true
				lastRevision = receipt.Revision
				lastHeartbeat = time.Now()
				delay = a.deps.interval
				a.mu.Lock()
				if a.state.Phase != "stopping" {
					a.state.Phase = "running"
					a.state.Message = "Данные переданы. Ожидаем обновления."
					a.state.LastSuccess = time.Now().Format(time.RFC3339Nano)
					a.state.LastContact = a.state.LastSuccess
					a.state.Revision = receipt.Revision
					a.state.Sent++
					if pending != nil {
						_ = a.rememberLocked(*pending)
						pending = nil
					}
				}
				a.mu.Unlock()
			} else {
				var failure *sendError
				if errors.As(err, &failure) && !failure.retry {
					a.bindingFailed(failure)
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

func (a *agent) bindingFailed(failure *sendError) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.state.Phase == "stopping" {
		return
	}
	_ = a.disarmLocked()
	if failure.code == 401 && !a.runGlobal && a.saved != nil && a.saved.GlobalID == "" && a.saved.PublicationID == a.state.Selected {
		if err := a.deps.store.Clear(); err != nil {
			a.saved.Token = ""
			a.state.ConfigError = "Не удалось удалить недействительный ключ с диска."
		} else {
			a.saved = nil
		}
		a.updateSavedLocked()
	}
	a.state.Phase = "failed"
	a.state.ErrorCode = failure.code
	a.state.Message = "Синхронизация остановлена. " + failure.message
	if failure.code == 422 {
		a.state.SourceReady = false
	}
	if failure.code == 409 {
		a.identity = MeetIdentity{}
		a.state.SourceVerified = false
		a.state.SourceReady = false
		a.state.PendingMatches = false
		a.state.Meet = nil
		a.state.Catalog = nil
		a.state.Matches = nil
		a.state.Selected = ""
		a.updateSavedLocked()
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
	// Permit only a top-level navigation to the harmless HTML page from the panel.
	// Cross-site API reads and all cross-site POST requests remain forbidden.
	landing := r.Method == http.MethodGet && r.URL.Path == "/" && r.Header.Get("Sec-Fetch-Mode") == "navigate" && r.Header.Get("Sec-Fetch-Dest") == "document"
	if r.Host != uiAddress || (r.Header.Get("Origin") != "" && r.Header.Get("Origin") != origin) || (r.Header.Get("Sec-Fetch-Site") == "cross-site" && !landing) {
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
		var body struct {
			PublicationID, Token             string
			Remember, Resume, ConfirmReplace bool
		}
		if err = decodeBody(w, r, &body); err == nil {
			err = a.startFromUIWithResume(r.Context(), body.PublicationID, body.Token, body.ConfirmReplace, body.Resume)
		}
	case "/system/key":
		var body struct{ Token *string }
		if err = decodeBody(w, r, &body); err == nil {
			if body.Token == nil {
				err = errors.New("Укажите общий ключ или пустую строку для удаления.")
			} else {
				err = a.setGlobalKey(r.Context(), *body.Token)
			}
		}
	case "/connect/preview":
		var body struct{ Ticket string }
		if err = decodeBody(w, r, &body); err == nil {
			err = a.previewConnection(r.Context(), body.Ticket)
		}
	case "/connect/cancel":
		var body struct{}
		if err = decodeBody(w, r, &body); err == nil {
			err = a.cancelConnection()
		}
	case "/stop":
		err = a.stopExplicit()
	case "/forget":
		err = a.forget()
	case "/startup":
		var body struct{ Enabled bool }
		if err = decodeBody(w, r, &body); err == nil {
			err = a.loginStartup(body.Enabled)
		}
	case "/exit":
		if state := a.snapshot(); state.Connecting || state.GlobalKeyChecking {
			jsonResponse(w, 400, map[string]string{"error": "Сначала завершите проверку подключения."})
			return
		}
		a.shutdown()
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
