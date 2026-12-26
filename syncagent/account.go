package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"time"
)

var errSession = errors.New("Сеанс завершён. Войдите снова.")

func (s sender) accountRequest(ctx context.Context, path, session string, payload, out any) error {
	body, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	defer clear(body)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimSuffix(s.endpoint, "/sync")+path, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	if session != "" {
		req.Header.Set("Authorization", "Bearer "+session)
	}
	resp, err := s.client.Do(req)
	if err != nil {
		return errors.New("Сервер SwimTab недоступен. Проверьте подключение.")
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case 401:
		if path == "/login" {
			return errors.New("Проверьте логин и пароль FTP.")
		}
		return errSession
	case 429:
		return errors.New("Слишком много попыток. Повторите через пять минут.")
	case 200:
		if json.NewDecoder(io.LimitReader(resp.Body, 16<<20)).Decode(out) == nil {
			return nil
		}
	}
	return errors.New("Сервер не подтвердил запрос Sync.")
}

func (s sender) allowedCatalog(ctx context.Context, session string) ([]CatalogEntry, error) {
	var response struct{ Competitions []CatalogEntry }
	err := s.accountRequest(ctx, "/catalog", session, struct{}{}, &response)
	return response.Competitions, err
}

// Only the Windows-protected session is persisted. A new sign-in never
// inherits permission to auto-resume from a previous account.
func (a *agent) account(ctx context.Context, username, password string, logout bool) error {
	a.mu.Lock()
	if a.deps.account == nil || a.deps.globalStore == nil || a.deps.store == nil {
		a.mu.Unlock()
		return errors.New("Защищённое хранилище Windows недоступно.")
	}
	if a.activeLocked() || a.state.Phase == "detecting" || a.state.GlobalKeyChecking || a.updating {
		a.mu.Unlock()
		return errors.New("Дождитесь завершения проверки или остановите передачу.")
	}
	if logout != (a.global != nil) {
		a.mu.Unlock()
		return errors.New("Состояние входа изменилось.")
	}
	if err := a.disarmLocked(); err != nil {
		a.mu.Unlock()
		return err
	}
	old := a.global
	source := a.state.Source
	a.state.GlobalKeyChecking = true
	a.mu.Unlock()
	defer func() { a.mu.Lock(); a.state.GlobalKeyChecking = false; a.mu.Unlock() }()
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	var next *globalCredential
	var revokeErr error
	if logout {
		var result struct{ OK bool }
		revokeErr = a.deps.account.accountRequest(ctx, "/logout", old.Token, struct{}{}, &result)
		if err := a.deps.globalStore.Clear(); err != nil {
			return errors.New("Не удалось удалить сеанс Windows.")
		}
	} else {
		username = strings.TrimSpace(username)
		if username == "" || password == "" {
			return errors.New("Введите логин и пароль FTP.")
		}
		var result struct{ Session, Username string }
		var id [32]byte
		if _, err := rand.Read(id[:]); err != nil {
			return err
		}
		if err := a.deps.account.accountRequest(ctx, "/login", "", map[string]string{"username": username, "password": password}, &result); err != nil {
			return err
		}
		next = &globalCredential{Source: source, Token: result.Session, Username: result.Username, ID: hex.EncodeToString(id[:])}
		if !next.valid() || !strings.EqualFold(next.Username, username) || a.deps.globalStore.Save(*next) != nil {
			return errors.New("Не удалось сохранить сеанс в Windows.")
		}
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	a.global = next
	a.state.Manual = false
	a.state.Username = ""
	a.state.GlobalKeyConfigured = next != nil
	if next != nil {
		a.state.Username = next.Username
	}
	a.identity = MeetIdentity{}
	a.state.Meet = nil
	a.state.SourceReady = false
	a.state.SourceVerified = false
	a.state.Catalog = nil
	a.state.Matches = nil
	a.state.Selected = ""
	a.state.Phase = "idle"
	a.state.Message = "Ожидаем Live Info."
	a.state.ConfigError = ""
	a.state.ErrorCode = 0
	a.saved = nil
	if err := a.deps.store.Clear(); err != nil {
		a.state.ConfigError = "Не удалось очистить прежнюю привязку."
	}
	a.updateSavedLocked()
	if revokeErr != nil && !errors.Is(revokeErr, errSession) {
		return errors.New("Выполнен локальный выход. Отзыв сеанса на сервере не подтверждён.")
	}
	return nil
}

func (a *agent) expireSessionLocked() {
	a.global = nil
	a.state.Manual = false
	a.state.Username = ""
	a.state.GlobalKeyConfigured = false
	a.state.Catalog = nil
	a.state.Selected = ""
	a.state.Matches = nil
	a.state.SourceVerified = false
	a.state.SourceReady = false
	a.state.Phase = "failed"
	a.state.ErrorCode = 401
	a.state.Message = errSession.Error()
	if a.deps.globalStore != nil {
		_ = a.deps.globalStore.Clear()
	}
	a.updateSavedLocked()
}

// A manual choice belongs to one Live Info competition and one catalog
// publication. A change of source, title or dates requires a new choice.
func (a *agent) manualTargetLocked() string {
	g := a.global
	if g == nil || !g.Manual || !identityEqual(g.ManualMeet, a.identity) {
		return ""
	}
	for _, entry := range a.state.Catalog {
		if entry.ID == g.ManualID && entry.Title == g.ManualTitle && datesOverlap(entry.SessionDates, a.identity.Dates) {
			return entry.ID
		}
	}
	return ""
}

func (a *agent) chooseTarget(manual bool, id, title, fingerprint string) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.global == nil || a.deps.account == nil {
		return errSession
	}
	if a.activeLocked() || a.state.GlobalKeyChecking || a.updating || a.state.Phase == "detecting" {
		return errors.New("Сначала остановите передачу или дождитесь окончания проверки.")
	}
	g := *a.global
	g.Manual = manual
	g.ManualID, g.ManualTitle, g.ManualMeet = "", "", MeetIdentity{}
	if manual && id != "" {
		if !a.state.SourceVerified || fingerprint == "" || fingerprint != a.identity.Fingerprint {
			return errors.New("Источник изменился. Обновите выбор.")
		}
		for _, entry := range a.state.Catalog {
			if entry.ID == id && entry.Title == title && title != "" && datesOverlap(entry.SessionDates, a.identity.Dates) {
				g.ManualID, g.ManualTitle, g.ManualMeet = id, title, a.identity
				break
			}
		}
		if g.ManualID == "" {
			return errors.New("Проверьте доступ и даты выбранного соревнования.")
		}
	}
	if err := a.disarmLocked(); err != nil {
		return err
	}
	if err := a.deps.globalStore.Save(g); err != nil {
		return errors.New("Не удалось сохранить выбор.")
	}
	a.global = &g
	a.state.Manual = manual
	a.state.Selected = a.globalTargetLocked()
	if manual {
		a.state.Selected = a.manualTargetLocked()
	}
	if a.state.SourceReady && a.state.SourceVerified {
		a.state.Phase = "ready"
	}
	return nil
}
