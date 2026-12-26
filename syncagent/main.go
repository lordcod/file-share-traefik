package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"runtime"
	"strings"
	"time"
)

const (
	uiAddress     = "127.0.0.1:18765"
	defaultSource = "http://127.0.0.1:3001"
	catalogURL    = "https://origin.swimtab.ru/catalog.json"
	panelURL      = "https://panel.swimtab.ru"
	syncURL       = panelURL + "/api/athletes/live/sync"
	syncInterval  = 7 * time.Second
	maxBackoff    = 60 * time.Second
)

type sendError struct {
	code    int
	retry   bool
	message string
}

func (e *sendError) Error() string { return e.message }

type sendReceipt struct {
	Published bool
	Revision  string
	Changed   bool
}

type sender struct {
	manualTitle string
	client      *http.Client
	endpoint    string
}

// Only known, machine-readable server validation codes may influence the
// message shown to the organizer. Never display arbitrary server response
// bodies: they could echo private Live Info records or untrusted strings.
func safeValidationMessage(body io.Reader) string {
	var response struct {
		Errors []struct {
			Field string `json:"field"`
			Code  string `json:"code"`
			Event int    `json:"event"`
		} `json:"errors"`
	}
	if json.NewDecoder(io.LimitReader(body, 4096)).Decode(&response) != nil {
		return ""
	}
	for _, issue := range response.Errors {
		if issue.Field == "resources" && issue.Code == "conflicting_heat_assignment" && issue.Event > 0 && issue.Event <= 100000 {
			return fmt.Sprintf("Live Info показывает одну заявку в нескольких заплывах дистанции №%d. Проверьте рассев в Meet Manager и перезапустите Live Info.", issue.Event)
		}
	}
	return ""
}

func newSender(endpoint string) sender {
	return sender{client: &http.Client{
		Timeout:       45 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}, endpoint: endpoint}
}

func (s sender) Send(ctx context.Context, publicationID, token string, resources map[string]json.RawMessage) (sendReceipt, error) {
	payload := map[string]any{"publication_id": publicationID, "resources": resources}
	if s.manualTitle != "" {
		payload["manual_title"] = s.manualTitle
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return sendReceipt{}, &sendError{message: "Неверный формат данных Live Info."}
	}
	if len(body) > 21*1024*1024 {
		return sendReceipt{}, &sendError{message: "Снимок Live Info превышает допустимый размер 21 МБ."}
	}
	return s.request(ctx, s.endpoint, token, body, false)
}

func (s sender) Heartbeat(ctx context.Context, publicationID, token string) (sendReceipt, error) {
	payload := map[string]string{"publication_id": publicationID}
	if s.manualTitle != "" {
		payload["manual_title"] = s.manualTitle
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return sendReceipt{}, &sendError{message: "Неверная публикация."}
	}
	return s.request(ctx, strings.TrimSuffix(s.endpoint, "/sync")+"/heartbeat", token, body, true)
}

func (s sender) request(ctx context.Context, endpoint, token string, body []byte, heartbeat bool) (sendReceipt, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return sendReceipt{}, &sendError{message: "Не удалось подготовить запрос."}
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	resp, err := s.client.Do(req)
	if err != nil {
		return sendReceipt{}, &sendError{retry: true, message: "Нет связи с сервером публикации."}
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusUnauthorized:
		return sendReceipt{}, &sendError{code: resp.StatusCode, message: "Сеанс завершён. Войдите снова."}
	case resp.StatusCode == http.StatusForbidden:
		return sendReceipt{}, &sendError{code: 403, message: "Нет прав FTP на публикацию. Проверьте доступ."}
	case resp.StatusCode == http.StatusConflict:
		return sendReceipt{}, &sendError{code: resp.StatusCode, message: "Сервер отклонил привязку соревнования. Проверьте название и даты."}
	case resp.StatusCode >= 500 || resp.StatusCode == 429 || resp.StatusCode == 408:
		return sendReceipt{}, &sendError{code: resp.StatusCode, retry: true, message: fmt.Sprintf("Сервер временно недоступен (HTTP %d).", resp.StatusCode)}
	case resp.StatusCode == http.StatusUnprocessableEntity:
		message := safeValidationMessage(resp.Body)
		if message == "" {
			message = "Сервер отклонил данные (HTTP 422). Проверьте рассев и привязку соревнования в Meet Manager."
		}
		return sendReceipt{}, &sendError{code: resp.StatusCode, message: message}
	case resp.StatusCode < 200 || resp.StatusCode >= 300:
		return sendReceipt{}, &sendError{code: resp.StatusCode, message: fmt.Sprintf("Сервер отклонил данные (HTTP %d). Проверьте источник и публикацию.", resp.StatusCode)}
	}
	var receipt sendReceipt
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&receipt); err != nil || (!heartbeat && (!receipt.Published || receipt.Revision == "")) {
		return sendReceipt{}, &sendError{retry: true, message: "Сервер не подтвердил публикацию."}
	}
	return receipt, nil
}

func validateBase(raw string) (string, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Host == "" || (u.Scheme != "http" && u.Scheme != "https") || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return "", errors.New("Укажите URL локального Live Info без логина, пароля или параметров.")
	}
	host := u.Hostname()
	ip := net.ParseIP(host)
	if !strings.EqualFold(host, "localhost") && (ip == nil || (!ip.IsLoopback() && !ip.IsPrivate())) {
		return "", errors.New("Укажите localhost или локальный IP-адрес Live Info.")
	}
	return strings.TrimRight(u.String(), "/"), nil
}

func inspectCLI(ctx context.Context, base string) error {
	base, err := validateBase(base)
	if err != nil {
		return err
	}
	identity, err := Inspect(ctx, base)
	if err != nil {
		return fmt.Errorf("не удалось обнаружить Live Info: %w", err)
	}
	store, err := platformGlobalStore()
	if err != nil || store == nil {
		return errors.New("Войдите в SwimTab Sync на Windows.")
	}
	session, err := store.Load()
	if err != nil || session == nil || session.Username == "" {
		return errors.New("Войдите в SwimTab Sync.")
	}
	entries, err := newSender(syncURL).allowedCatalog(ctx, session.Token)
	if err != nil {
		return err
	}
	matches := MatchCatalog(identity, entries)
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(map[string]any{"identity": identity, "matches": matches, "catalogCount": len(entries)})
}

func existingAgent() bool {
	client := &http.Client{Timeout: 2 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Get("http://" + uiAddress + "/health")
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	var health struct{ Agent string }
	return resp.StatusCode == 200 && json.NewDecoder(io.LimitReader(resp.Body, 1024)).Decode(&health) == nil && health.Agent == "swimtab-live-info-v1"
}

func openUI() error {
	switch runtime.GOOS {
	case "windows":
		return exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", "http://"+uiAddress+"/").Start()
	case "darwin":
		return exec.Command("open", "http://"+uiAddress+"/").Start()
	default:
		return exec.Command("xdg-open", "http://"+uiAddress+"/").Start()
	}
}

func run() error {
	inspect := flag.Bool("inspect", false, "обнаружить соревнование и вывести каталог без публикации")
	installerStop := flag.Bool("installer-stop", false, "штатное завершение работающего Sync перед обновлением")
	installerCheck := flag.Bool("installer-check", false, "проверка работающего Sync перед установкой")
	noOpen := flag.Bool("no-open", false, "не открывать браузер")
	base := flag.String("source", defaultSource, "адрес Live Info")
	flag.Parse()
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt)
	defer cancel()
	if *installerCheck {
		running, err := checkForInstall(ctx)
		if err != nil {
			return err
		}
		if running {
			os.Exit(2)
		}
		return nil
	}
	if *installerStop {
		// Installer has obtained consent before calling this maintenance command.
		// It must never start another agent, send data or disarm the saved pairing.
		return stopForInstall(ctx)
	}
	if *inspect {
		inspectCtx, stop := context.WithTimeout(ctx, 60*time.Second)
		defer stop()
		return inspectCLI(inspectCtx, *base)
	}
	source, err := validateBase(*base)
	if err != nil {
		return err
	}
	listener, err := net.Listen("tcp4", uiAddress)
	if err != nil {
		if existingAgent() {
			if *noOpen {
				return nil
			}
			return openUI()
		}
		return fmt.Errorf("не удалось открыть локальную панель %s: %w", uiAddress, err)
	}
	defer listener.Close()
	store, _ := platformStore()
	globalStore, _ := platformGlobalStore()
	startupOn, startupErr := startupEnabled()
	var startup func(bool) error
	if startupErr == nil {
		startup = setStartup
	}
	remote := newSender(syncURL)
	agent, err := newAgent(source, agentDeps{
		inspect: Inspect,
		match:   MatchCatalog, collect: Collect, send: remote.Send, heartbeat: remote.Heartbeat,
		preflight: func(ctx context.Context, source string, expected MeetIdentity) error {
			_, _, err := Collect(ctx, source, expected)
			return err
		},
		account: &remote,
		store:   store, startup: startup, startupOn: startupOn,
		globalStore: globalStore,
		interval:    syncInterval, maxBackoff: maxBackoff,
	}, cancel)
	if err != nil {
		return err
	}
	updates := newUpdateController(ctx, agent)
	server := &http.Server{Handler: updates, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 90 * time.Second, IdleTimeout: 30 * time.Second}
	trayCleanup, trayErr := startTray(ctx, func() {
		if err := openUI(); err != nil {
			showLaunchError("Не удалось открыть браузер.")
		}
	}, agent.stop, cancel, func() string { return agent.snapshot().Message })
	if trayErr != nil {
		showLaunchError("Не удалось запустить значок SwimTab. Управление доступно в браузере.")
	} else if trayCleanup != nil {
		defer trayCleanup()
	}
	go WatchAgent(ctx, agent, WatchOptions{AllowResume: true})
	go updates.run()
	go func() {
		<-ctx.Done()
		agent.shutdown()
		shutdown, done := context.WithTimeout(context.Background(), 5*time.Second)
		defer done()
		_ = server.Shutdown(shutdown)
	}()
	fmt.Println("SwimTab Live Info: http://" + uiAddress + "/")
	if !*noOpen {
		err := openUI()
		if err != nil {
			showLaunchError("Не удалось открыть браузер. Откройте http://" + uiAddress + "/ вручную.")
		}
	}
	if err := server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		if !strings.Contains(strings.Join(os.Args[1:], " "), "--inspect") && !strings.Contains(strings.Join(os.Args[1:], " "), "--installer-") {
			showLaunchError(err.Error())
		}
		os.Exit(1)
	}
}
