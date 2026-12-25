package main

// Functions for the explicit swimtab-sync://connect?ticket=... handoff.
// A ticket is a one-time credential. Never print it, include it in errors,
// send it as a URL query, or store it on disk. A URL fragment stays local to
// the browser and must be removed immediately by the browser UI after reading.

import (
	"errors"
	"os/exec"
	"regexp"
	"runtime"
)

const (
	connectPrefix = "swimtab-sync://connect?ticket="
	connectUIBase = "http://127.0.0.1:18765/#connect="
)

var (
	connectTicketPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{43}$`)
	ErrInvalidConnectURI = errors.New("invalid SwimTab connection link")
)

// ParseConnectURI accepts exactly the documented canonical custom-protocol
// URI. No other host, path, query parameter, fragment, percent escaping,
// whitespace or extra data are accepted. Returned errors never echo tickets.
func ParseConnectURI(raw string) (string, error) {
	if len(raw) != len(connectPrefix)+43 || raw[:len(connectPrefix)] != connectPrefix {
		return "", ErrInvalidConnectURI
	}
	ticket := raw[len(connectPrefix):]
	if !connectTicketPattern.MatchString(ticket) {
		return "", ErrInvalidConnectURI
	}
	return ticket, nil
}

// ConnectUIURL validates the one-time ticket before embedding it in a browser
// fragment. HTTP requests never include this fragment in their request target.
func ConnectUIURL(ticket string) (string, error) {
	if !connectTicketPattern.MatchString(ticket) {
		return "", ErrInvalidConnectURI
	}
	return connectUIBase + ticket, nil
}

// OpenConnectUI routes the launch to the localhost UI, whether this is the
// first agent process or an already-running instance. The caller must ensure
// that the UI is accepting connections before calling it on first launch.
// Opening a browser is the only side effect: it cannot start synchronization.
func OpenConnectUI(ticket string) error {
	url, err := ConnectUIURL(ticket)
	if err != nil {
		return err
	}
	switch runtime.GOOS {
	case "windows":
		return exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", url).Start()
	case "darwin":
		return exec.Command("open", url).Start()
	default:
		return exec.Command("xdg-open", url).Start()
	}
}
