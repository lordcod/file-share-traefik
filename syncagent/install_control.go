package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"regexp"
	"runtime"
	"strings"
	"syscall"
	"time"
)

const installStopTimeout = 15 * time.Second

var (
	installNonce = regexp.MustCompile(`<script nonce="([0-9a-f]{64})">`)
	installCSRF  = regexp.MustCompile(`const csrf="([0-9a-f]{64})";`)
)

// stopForInstall is used before replacing the installed executable. Never
// launch the UI, modify the registry, or kill a process from this path.
func stopForInstall(ctx context.Context) error {
	return stopForInstallAt(ctx, uiAddress)
}

// The alternate address is solely for isolated loopback tests.
func stopForInstallAt(ctx context.Context, addr string) error {
	_, err := installControlAt(ctx, addr, true)
	return err
}

// checkForInstall verifies the agent without requesting shutdown.
func checkForInstall(ctx context.Context) (bool, error) {
	return checkForInstallAt(ctx, uiAddress)
}

func checkForInstallAt(ctx context.Context, addr string) (bool, error) {
	return installControlAt(ctx, addr, false)
}

// Both installer modes use precisely the same fail-closed verification.
// The result indicates whether a verified agent was present at the probe.
func installControlAt(ctx context.Context, addr string, stop bool) (bool, error) {
	host, port, err := net.SplitHostPort(addr)
	if err != nil || host != "127.0.0.1" || port == "" {
		return false, errors.New("Недопустимый адрес локального SwimTab Sync.")
	}
	ctx, cancel := context.WithTimeout(ctx, installStopTimeout)
	defer cancel()
	open, err := installListener(ctx, addr)
	if err != nil {
		return false, errors.New("Не удалось проверить локальный порт SwimTab Sync.")
	}
	if !open {
		return false, nil
	}
	transport := &http.Transport{
		Proxy: nil, DisableKeepAlives: true,
		DialContext: (&net.Dialer{Timeout: 2 * time.Second}).DialContext,
	}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, Timeout: 4 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	origin := "http://" + addr
	request := func(method, path, nonce string, limit int64) ([]byte, http.Header, error) {
		var body io.Reader
		if method == http.MethodPost {
			body = strings.NewReader("{}")
		}
		req, err := http.NewRequestWithContext(ctx, method, origin+path, body)
		if err != nil {
			return nil, nil, errors.New("Не удалось сформировать локальный запрос.")
		}
		if method == http.MethodPost {
			req.Header.Set("Origin", origin)
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("X-CSRF-Token", nonce)
		}
		resp, err := client.Do(req)
		if err != nil {
			return nil, nil, errors.New("Локальный запрос не выполнен.")
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return nil, nil, errors.New("Локальный запрос отклонён.")
		}
		data, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
		if err != nil || int64(len(data)) > limit {
			return nil, nil, errors.New("Неверный ответ локального сервера.")
		}
		return data, resp.Header, nil
	}
	health, _, err := request(http.MethodGet, "/health", "", 1024)
	var marker struct{ Agent string }
	if err != nil || json.Unmarshal(health, &marker) != nil || marker.Agent != "swimtab-live-info-v1" {
		return false, errors.New("Локальный порт занят неизвестным приложением; завершение отменено.")
	}
	html, headers, err := request(http.MethodGet, "/", "", 256*1024)
	if err != nil || !strings.Contains(string(html), "<title>SwimTab Sync</title>") {
		return false, errors.New("Не удалось подтвердить локальную панель SwimTab Sync; завершение отменено.")
	}
	nonces, tokens := installNonce.FindAllSubmatch(html, -1), installCSRF.FindAllSubmatch(html, -1)
	if len(nonces) != 1 || len(tokens) != 1 || string(nonces[0][1]) != string(tokens[0][1]) {
		return false, errors.New("Не удалось проверить защиту локальной панели; завершение отменено.")
	}
	nonce := string(nonces[0][1])
	if !strings.Contains(headers.Get("Content-Security-Policy"), "'nonce-"+nonce+"'") {
		return false, errors.New("Не удалось проверить защиту локальной панели; завершение отменено.")
	}
	if !stop {
		return true, nil
	}
	response, _, err := request(http.MethodPost, "/exit", nonce, 1024)
	var receipt struct{ OK bool }
	if err != nil || json.Unmarshal(response, &receipt) != nil || !receipt.OK {
		return false, errors.New("SwimTab Sync не подтвердил завершение. Закройте приложение вручную.")
	}
	for {
		open, err = installListener(ctx, addr)
		if err != nil {
			return false, errors.New("Не удалось дождаться освобождения порта SwimTab Sync.")
		}
		if !open {
			return true, nil
		}
		timer := time.NewTimer(100 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			return false, errors.New("SwimTab Sync не освободил локальный порт. Закройте приложение вручную.")
		case <-timer.C:
		}
	}
}

func installListener(ctx context.Context, addr string) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}
	conn, err := (&net.Dialer{Timeout: time.Second}).DialContext(ctx, "tcp4", addr)
	if err == nil {
		_ = conn.Close()
		return true, nil
	}
	// WSAECONNREFUSED is the native Winsock error on older Go/Windows
	// versions. Other errors (timeout, access denied) are not absence.
	if errors.Is(err, syscall.ECONNREFUSED) || (runtime.GOOS == "windows" && errors.Is(err, syscall.Errno(10061))) {
		return false, nil
	}
	return false, err
}
