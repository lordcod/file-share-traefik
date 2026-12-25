package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"time"
)

// The panel issues a short-lived, single-use grant. It is not the permanent
// synchronization key. Neither grant nor key is ever returned in local state.
type connectReceipt struct {
	PublicationID string `json:"publication_id"`
	ExpectedName  string `json:"expected_name"`
	LiveConnected bool   `json:"live_connected"`
	Reusable      bool   `json:"reusable"`
	Token         string `json:"token"`
	Reused        bool   `json:"reused"`
}

type connectError struct{ status int }

func (e *connectError) Error() string {
	switch e.status {
	case 410, 401, 403:
		return "Ссылка для подключения больше не действует. Откройте SwimTab Sync заново из панели."
	case 409:
		return "Подключение на сервере изменилось. Откройте Sync заново и подтвердите замену."
	default:
		return "Не удалось подтвердить подключение в SwimTab. Проверьте интернет и повторите попытку."
	}
}

func (s sender) connect(ctx context.Context, action, ticket, currentToken string, confirm bool) (connectReceipt, error) {
	if !tokenPattern.MatchString(ticket) || (currentToken != "" && !tokenPattern.MatchString(currentToken)) || (action != "preview" && action != "claim") {
		return connectReceipt{}, &connectError{status: 410}
	}
	payload := map[string]any{"ticket": ticket}
	if currentToken != "" {
		payload["current_token"] = currentToken
	}
	if action == "claim" {
		payload["confirm_replace"] = confirm
	}
	data, err := json.Marshal(payload)
	if err != nil {
		return connectReceipt{}, &connectError{}
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	endpoint := strings.TrimSuffix(s.endpoint, "/sync") + "/connect/" + action
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(data))
	if err != nil {
		return connectReceipt{}, &connectError{}
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	resp, err := s.client.Do(req)
	if err != nil {
		return connectReceipt{}, &connectError{}
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return connectReceipt{}, &connectError{status: resp.StatusCode}
	}
	var result connectReceipt
	if json.NewDecoder(io.LimitReader(resp.Body, 8192)).Decode(&result) != nil || result.PublicationID == "" || len(result.PublicationID) > 1024 || normalizeText(result.ExpectedName) == "" || len(result.ExpectedName) > 2048 || (action == "claim" && !tokenPattern.MatchString(result.Token)) || (action == "preview" && result.Token != "") {
		return connectReceipt{}, &connectError{}
	}
	return result, nil
}

func (s sender) PreviewConnect(ctx context.Context, ticket, currentToken string) (connectReceipt, error) {
	return s.connect(ctx, "preview", ticket, currentToken, false)
}

func (s sender) ClaimConnect(ctx context.Context, ticket, currentToken string, confirm bool) (connectReceipt, error) {
	return s.connect(ctx, "claim", ticket, currentToken, confirm)
}

func (a *agent) clearPendingLocked() {
	a.pendingTicket = ""
	a.pendingConnected = false
	a.pendingReusable = false
	a.state.PendingPublication = ""
	a.state.PendingName = ""
	a.state.PendingReplace = false
	a.state.PendingMatches = false
}

func (a *agent) updatePendingLocked() {
	if a.pendingTicket == "" {
		return
	}
	a.state.PendingMatches = false
	a.state.PendingReplace = a.pendingConnected && (!a.pendingReusable || !a.state.SavedUsable || a.state.SavedPublication != a.state.PendingPublication)
	for _, entry := range a.state.Catalog {
		if entry.ID != a.state.PendingPublication {
			continue
		}
		a.state.Selected = entry.ID
		dateOK := len(entry.SessionDates) == 0
		for _, date := range entry.SessionDates {
			for _, actual := range a.identity.Dates {
				if date == actual {
					dateOK = true
				}
			}
		}
		a.state.PendingMatches = a.state.SourceVerified && dateOK && normalizeText(a.identity.Name) == normalizeText(a.state.PendingName)
		break
	}
}

func (a *agent) previewConnection(ctx context.Context, ticket string) error {
	if !tokenPattern.MatchString(ticket) {
		return &connectError{status: 410}
	}
	a.mu.Lock()
	if a.updating || a.state.GlobalKeyChecking || a.state.Connecting {
		a.mu.Unlock()
		return errors.New("Проверка подключения уже выполняется.")
	}
	if a.deps.previewConnect == nil {
		a.mu.Unlock()
		return errors.New("Открытие из панели недоступно в этой версии.")
	}
	currentToken := ""
	if a.saved != nil && a.saved.valid() {
		currentToken = a.saved.Token
	}
	// Opening the very same running publication is just navigation to its
	// existing controls. A different target must never replace a running job.
	if a.activeLocked() {
		selected, meet := a.state.Selected, a.state.RunMeet
		a.mu.Unlock()
		result, err := a.deps.previewConnect(ctx, ticket, currentToken)
		if err != nil {
			return err
		}
		a.mu.Lock()
		defer a.mu.Unlock()
		if a.activeLocked() && a.state.Selected == selected && result.PublicationID == selected && normalizeText(result.ExpectedName) == normalizeText(meet) {
			return nil
		}
		return errors.New("Сначала остановите текущую синхронизацию, затем откройте нужное соревнование из панели.")
	}
	a.state.Connecting = true
	a.mu.Unlock()
	result, err := a.deps.previewConnect(ctx, ticket, currentToken)
	a.mu.Lock()
	defer a.mu.Unlock()
	a.state.Connecting = false
	if err != nil {
		return err
	}
	a.clearPendingLocked()
	a.pendingTicket = ticket
	a.pendingConnected = result.LiveConnected
	a.pendingReusable = result.Reusable
	a.state.PendingPublication = result.PublicationID
	a.state.PendingName = result.ExpectedName
	a.updatePendingLocked()
	return nil
}

func (a *agent) cancelConnection() error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.activeLocked() || a.state.Connecting {
		return errors.New("Сначала завершите текущее действие.")
	}
	a.clearPendingLocked()
	return nil
}

// A local, explicit Start is the only operation allowed to exchange the grant
// for a key. Detection, preview, launch and catalog selection cannot do so.
func (a *agent) startFromUI(ctx context.Context, publicationID, token string, confirmReplace bool) error {
	return a.startFromUIWithResume(ctx, publicationID, token, confirmReplace, false)
}

func (a *agent) startFromUIWithResume(ctx context.Context, publicationID, token string, confirmReplace, resumeGlobal bool) error {
	a.mu.Lock()
	remember := a.deps.store != nil
	if a.pendingTicket == "" {
		defer a.mu.Unlock()
		if a.global != nil && (strings.TrimSpace(token) == "" || strings.TrimSpace(token) == a.global.Token) {
			return a.startLocked(publicationID, "", remember, resumeGlobal && remember)
		}
		return a.startLocked(publicationID, strings.TrimSpace(token), remember, remember)
	}
	if a.updating || a.state.GlobalKeyChecking || a.activeLocked() || a.state.Phase == "detecting" || a.state.Connecting {
		a.mu.Unlock()
		return errors.New("Сначала завершите текущую проверку или остановите синхронизацию.")
	}
	if publicationID != a.state.PendingPublication || strings.TrimSpace(token) != "" || !a.state.PendingMatches || !a.state.SourceReady || !a.state.SourceVerified || a.deps.claimConnect == nil {
		a.mu.Unlock()
		return errors.New("Проверьте, что открыто нужное соревнование и данные Live Info готовы. Для другой публикации откройте её из панели.")
	}
	if a.state.PendingReplace && !confirmReplace {
		a.mu.Unlock()
		return errors.New("Подтвердите замену действующего подключения.")
	}
	identity, source, ticket, expectedName := a.identity, a.state.Source, a.pendingTicket, a.state.PendingName
	if remember && !(pairing{Source: source, PublicationID: publicationID, Identity: identity, Token: strings.Repeat("x", 43)}).valid() {
		a.mu.Unlock()
		return errors.New("Не удалось подтвердить стабильную привязку. Проверьте соревнование снова.")
	}
	currentToken := ""
	if a.saved != nil && a.state.SavedUsable && a.saved.PublicationID == publicationID {
		currentToken = a.saved.Token
	}
	a.state.Connecting = true
	a.mu.Unlock()
	// The source may have changed since automatic discovery. Re-read before
	// claiming (which may rotate a key) and fail closed on any conflict.
	checkCtx, cancel := context.WithTimeout(ctx, 60*time.Second)
	actual, err := a.deps.inspect(checkCtx, source)
	if err == nil && !identityEqual(identity, actual) {
		err = ErrMeetChanged
	}
	if err == nil && a.deps.preflight != nil {
		err = a.deps.preflight(checkCtx, source, identity)
	}
	cancel()
	if err != nil {
		a.mu.Lock()
		defer a.mu.Unlock()
		a.state.Connecting = false
		a.state.SourceReady = false
		a.state.Phase = "blocked"
		a.state.Message = "Данные Live Info изменились или недоступны. Проверьте соревнование снова. Подключение на сервере не менялось."
		var conflict *SourceHeatConflict
		if errors.As(err, &conflict) {
			a.state.Message = conflict.Error()
		}
		if errors.Is(err, ErrMeetChanged) {
			a.state.SourceVerified = false
			a.state.PendingMatches = false
		}
		return errors.New(a.state.Message)
	}
	result, err := a.deps.claimConnect(ctx, ticket, currentToken, confirmReplace)
	a.mu.Lock()
	defer a.mu.Unlock()
	a.state.Connecting = false
	if err != nil {
		var failure *connectError
		if errors.As(err, &failure) && (failure.status == 410 || failure.status == 409 || failure.status == 401 || failure.status == 403) {
			a.clearPendingLocked()
		}
		return err
	}
	if result.PublicationID != publicationID || normalizeText(result.ExpectedName) != normalizeText(expectedName) || !tokenPattern.MatchString(result.Token) {
		a.clearPendingLocked()
		return &connectError{}
	}
	a.clearPendingLocked()
	// Save the newly claimed key immediately, but do not arm automatic resume
	// until the first successful send. If the network fails, the key is not lost.
	if remember {
		if err = a.rememberLocked(pairing{Source: source, PublicationID: publicationID, Identity: identity, Token: result.Token, Resume: false}); err != nil {
			return err
		}
	}
	return a.startLocked(publicationID, result.Token, remember, remember)
}
