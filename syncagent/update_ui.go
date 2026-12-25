package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// Updating the program is independent of the publication, source and key.
// This controller never accepts a download URL or an executable path from UI.
type updateUIState struct {
	Version, AvailableVersion, Message, LastChecked          string
	Installed, AutoEnabled, Checking, Installing, CanInstall bool
}

type updateController struct {
	ctx       context.Context
	agent     *agent
	mu        sync.Mutex
	state     updateUIState
	available *UpdateInfo
	attempted string
	prefsPath string
	check     func(context.Context) (*UpdateInfo, error)
	download  func(context.Context, UpdateInfo) (VerifiedUpdate, error)
	install   func(context.Context, *agent, VerifiedUpdate, bool) error
}

func updatePreferencesPath() string {
	root := os.Getenv("LOCALAPPDATA")
	if root == "" || !filepath.IsAbs(root) {
		return ""
	}
	return filepath.Join(root, "SwimTab", "LiveInfo", "updates.json")
}

func loadAutoUpdate(path string) bool {
	if path == "" {
		return false
	}
	data, err := os.ReadFile(path)
	var prefs struct{ Enabled bool }
	return err == nil && len(data) <= 1024 && json.Unmarshal(data, &prefs) == nil && prefs.Enabled
}

func saveAutoUpdate(path string, enabled bool) error {
	if path == "" {
		return errors.New("Не удалось определить папку настроек обновления.")
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(path), "updates-*.tmp")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if err = json.NewEncoder(f).Encode(struct{ Enabled bool }{enabled}); err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

func newUpdateController(ctx context.Context, a *agent) *updateController {
	installed := UpdateInstalled()
	path := updatePreferencesPath()
	u := &updateController{ctx: ctx, agent: a, prefsPath: path,
		check: CheckUpdate, download: DownloadVerifiedUpdate, install: InstallVerifiedUpdate,
		state: updateUIState{Version: agentVersion, Installed: installed, AutoEnabled: installed && loadAutoUpdate(path)}}
	if !installed {
		u.state.Message = "Автообновление доступно для программы, установленной через SwimTab Sync Setup."
	}
	return u
}

func (u *updateController) safeToInstall() bool {
	if u.agent == nil {
		return false
	}
	s := u.agent.snapshot()
	// An automatic install must not interrupt a transfer, discovery, key
	// verification, or a connection ticket waiting for confirmation.
	switch s.Phase {
	case "idle", "ready", "stopped", "failed", "unavailable", "blocked":
		return !s.Connecting && !s.GlobalKeyChecking && !s.Updating && s.PendingPublication == ""
	default:
		return false
	}
}

func (u *updateController) snapshot() updateUIState {
	safe := u.safeToInstall()
	u.mu.Lock()
	defer u.mu.Unlock()
	s := u.state
	s.CanInstall = safe && s.Installed && s.AvailableVersion != "" && !s.Checking && !s.Installing
	return s
}

func (u *updateController) run() {
	if !u.state.Installed {
		return
	}
	u.beginCheck()
	check := time.NewTicker(6 * time.Hour)
	defer check.Stop()
	install := time.NewTicker(30 * time.Second)
	defer install.Stop()
	for {
		select {
		case <-u.ctx.Done():
			return
		case <-check.C:
			u.beginCheck()
		case <-install.C:
			_ = u.beginInstall(true)
		}
	}
}

func (u *updateController) beginCheck() {
	u.mu.Lock()
	if !u.state.Installed || u.state.Checking || u.state.Installing || u.ctx.Err() != nil {
		u.mu.Unlock()
		return
	}
	u.state.Checking = true
	u.state.Message = "Проверяем наличие новой версии…"
	u.mu.Unlock()
	go func() {
		ctx, cancel := context.WithTimeout(u.ctx, 45*time.Second)
		defer cancel()
		info, err := u.check(ctx)
		u.mu.Lock()
		defer u.mu.Unlock()
		u.state.Checking = false
		u.state.LastChecked = time.Now().Format(time.RFC3339)
		if err != nil {
			u.available = nil
			u.state.AvailableVersion = ""
			u.state.Message = "Не удалось проверить обновление. Повторите попытку."
			return
		}
		u.available = info
		if info == nil {
			u.state.AvailableVersion = ""
			u.state.Message = "Установлена актуальная версия."
			return
		}
		u.state.AvailableVersion = info.Version
		u.state.Message = "Доступно обновление SwimTab Sync."
	}()
}

func (u *updateController) beginInstall(auto bool) error {
	if !u.safeToInstall() {
		return errors.New("Остановите синхронизацию перед обновлением программы.")
	}
	u.mu.Lock()
	if !u.state.Installed || u.available == nil || u.state.Checking || u.state.Installing || u.ctx.Err() != nil {
		u.mu.Unlock()
		return errors.New("Нет готового обновления.")
	}
	if auto && (!u.state.AutoEnabled || u.attempted == u.available.Version) {
		u.mu.Unlock()
		return nil
	}
	info := *u.available
	u.state.Installing = true
	u.attempted = info.Version
	u.state.Message = "Загружаем и проверяем установщик…"
	u.mu.Unlock()
	go func() {
		ctx, cancel := context.WithTimeout(u.ctx, 3*time.Minute)
		defer cancel()
		pkg, err := u.download(ctx, info)
		if err == nil {
			// Check the guard again after download; the user may have started
			// synchronizing. InstallVerifiedUpdate also reserves the agent atomically.
			if !u.safeToInstall() {
				err = ErrUpdateBusy
			} else {
				u.mu.Lock()
				u.state.Message = "Установщик проверен. Выполняем обновление программы…"
				u.mu.Unlock()
				err = u.install(ctx, u.agent, pkg, true)
			}
			if err != nil {
				pkg.Cleanup()
			}
		}
		u.mu.Lock()
		defer u.mu.Unlock()
		if err != nil {
			u.state.Installing = false
			if errors.Is(err, ErrUpdateBusy) {
				u.attempted = ""
				u.state.Message = "Синхронизация началась. Обновление отложено."
				return
			}
			u.state.Message = "Обновление не установлено. Проверьте состояние программы и повторите попытку."
			return
		}
		u.state.Installing = false
		u.available = nil
		u.state.AvailableVersion = ""
		u.state.Message = "Установка завершена. Если Sync не перезапустился, откройте его из меню «Пуск»."
	}()
	return nil
}

func (u *updateController) setAuto(enabled bool) error {
	u.mu.Lock()
	defer u.mu.Unlock()
	if !u.state.Installed || u.state.Installing {
		return errors.New("Настройка автообновления сейчас недоступна.")
	}
	if err := saveAutoUpdate(u.prefsPath, enabled); err != nil {
		return errors.New("Не удалось сохранить настройку автообновления.")
	}
	u.state.AutoEnabled = enabled
	if enabled {
		u.attempted = ""
	}
	return nil
}

// This wrapper shares the agent's loopback/Origin/CSRF contract. It exposes
// only state and fixed update actions, never a secret, URL or local path.
func (u *updateController) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if !strings.HasPrefix(r.URL.Path, "/updates/") {
		u.agent.ServeHTTP(w, r)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Referrer-Policy", "no-referrer")
	origin := "http://" + uiAddress
	if r.Host != uiAddress || (r.Header.Get("Origin") != "" && r.Header.Get("Origin") != origin) || r.Header.Get("Sec-Fetch-Site") == "cross-site" {
		http.Error(w, "Forbidden", 403)
		return
	}
	if r.Method == http.MethodGet && r.URL.Path == "/updates/status" {
		jsonResponse(w, 200, u.snapshot())
		return
	}
	if r.Method != http.MethodPost {
		http.Error(w, "Method not allowed", 405)
		return
	}
	if r.Header.Get("Origin") != origin || r.Header.Get("X-CSRF-Token") != u.agent.csrf || !strings.EqualFold(strings.TrimSpace(strings.Split(r.Header.Get("Content-Type"), ";")[0]), "application/json") {
		http.Error(w, "Forbidden", 403)
		return
	}
	var err error
	switch r.URL.Path {
	case "/updates/check":
		var body struct{}
		if err = decodeBody(w, r, &body); err == nil {
			u.beginCheck()
		}
	case "/updates/install":
		var body struct{ Confirmed bool }
		if err = decodeBody(w, r, &body); err == nil {
			if !body.Confirmed {
				err = errors.New("Подтвердите установку обновления.")
			} else {
				err = u.beginInstall(false)
			}
		}
	case "/updates/auto":
		var body struct{ Enabled *bool }
		if err = decodeBody(w, r, &body); err == nil {
			if body.Enabled == nil {
				err = errors.New("Укажите настройку обновления.")
			} else {
				err = u.setAuto(*body.Enabled)
			}
		}
	default:
		http.NotFound(w, r)
		return
	}
	if err != nil {
		jsonResponse(w, 400, map[string]string{"error": err.Error()})
		return
	}
	jsonResponse(w, 200, u.snapshot())
}
