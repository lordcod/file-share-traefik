package main

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestInstallerStopNoListener(t *testing.T) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := listener.Addr().String()
	if err := listener.Close(); err != nil {
		t.Fatal(err)
	}
	if present, err := checkForInstallAt(context.Background(), addr); err != nil || present {
		t.Fatalf("absent listener: present=%v err=%v", present, err)
	}
	if err := stopForInstallAt(context.Background(), addr); err != nil {
		t.Fatal(err)
	}
}

func TestInstallerStopVerifiedAgent(t *testing.T) {
	const nonce = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	var exits atomic.Int32
	var server *httptest.Server
	server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/health":
			fmt.Fprint(w, `{"agent":"swimtab-live-info-v1"}`)
		case "/":
			w.Header().Set("Content-Security-Policy", "script-src 'nonce-"+nonce+"'")
			fmt.Fprintf(w, `<title>SwimTab Sync</title><script nonce="%s">const csrf="%s";</script>`, nonce, nonce)
		case "/exit":
			exits.Add(1)
			body, _ := io.ReadAll(r.Body)
			if r.Method != http.MethodPost || r.Host != server.Listener.Addr().String() ||
				r.Header.Get("Origin") != server.URL || r.Header.Get("X-CSRF-Token") != nonce ||
				r.Header.Get("Content-Type") != "application/json" || string(body) != "{}" {
				t.Error("invalid shutdown request")
				http.Error(w, "Forbidden", http.StatusForbidden)
				return
			}
			fmt.Fprint(w, `{"ok":true}`)
			// Acknowledgement precedes release, as in the actual agent.
			go func() {
				time.Sleep(150 * time.Millisecond)
				server.Close()
			}()
		default:
			t.Error("unexpected request")
			http.NotFound(w, r)
		}
	}))
	defer server.Close()
	if err := stopForInstallAt(context.Background(), server.Listener.Addr().String()); err != nil {
		t.Fatal(err)
	}
	if exits.Load() != 1 {
		t.Fatal("expected exactly one exit request")
	}
}

func TestInstallerStopForeignOrUnverifiedListener(t *testing.T) {
	const nonce = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	validHTML := fmt.Sprintf(`<title>SwimTab Sync</title><script nonce="%s">const csrf="%s";</script>`, nonce, nonce)
	for _, tc := range []struct {
		name, health, html, csp string
	}{
		{"wrong health", `{"agent":"different"}`, validHTML, "script-src 'nonce-" + nonce + "'"},
		{"wrong title", `{"agent":"swimtab-live-info-v1"}`, strings.Replace(validHTML, "SwimTab Sync", "Other", 1), "script-src 'nonce-" + nonce + "'"},
		{"missing CSRF", `{"agent":"swimtab-live-info-v1"}`, "<title>SwimTab Sync</title>", ""},
		{"mismatched nonce", `{"agent":"swimtab-live-info-v1"}`, strings.Replace(validHTML, nonce, strings.Repeat("a", 64), 1), "script-src 'nonce-" + nonce + "'"},
		{"wrong CSP", `{"agent":"swimtab-live-info-v1"}`, validHTML, "script-src 'none'"},
		{"oversized health", strings.Repeat("x", 1025), validHTML, "script-src 'nonce-" + nonce + "'"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var exits atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/health":
					fmt.Fprint(w, tc.health)
				case "/":
					w.Header().Set("Content-Security-Policy", tc.csp)
					fmt.Fprint(w, tc.html)
				case "/exit":
					exits.Add(1)
				}
			}))
			defer server.Close()
			if present, err := checkForInstallAt(context.Background(), server.Listener.Addr().String()); err == nil || present || exits.Load() != 0 {
				t.Fatal("check must reject an unverified listener without POST")
			}
			err := stopForInstallAt(context.Background(), server.Listener.Addr().String())
			if err == nil || exits.Load() != 0 {
				t.Fatal("unverified listener must not receive exit")
			}
			if strings.Contains(err.Error(), nonce) {
				t.Fatal("nonce leaked")
			}
		})
	}
}

func TestInstallerStopRefusesRedirect(t *testing.T) {
	var calls atomic.Int32
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { calls.Add(1) }))
	defer target.Close()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL, http.StatusFound)
	}))
	defer server.Close()
	if present, err := checkForInstallAt(context.Background(), server.Listener.Addr().String()); err == nil || present || calls.Load() != 0 {
		t.Fatal("check must not follow redirects")
	}
	if stopForInstallAt(context.Background(), server.Listener.Addr().String()) == nil || calls.Load() != 0 {
		t.Fatal("redirect must not be followed")
	}
}

func TestInstallerStopRejectedOrPortRemainsOpen(t *testing.T) {
	nonce := strings.Repeat("b", 64)
	for _, accepted := range []bool{false, true} {
		t.Run(fmt.Sprint(accepted), func(t *testing.T) {
			var exits atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/health":
					fmt.Fprint(w, `{"agent":"swimtab-live-info-v1"}`)
				case "/":
					w.Header().Set("Content-Security-Policy", "script-src 'nonce-"+nonce+"'")
					fmt.Fprintf(w, `<title>SwimTab Sync</title><script nonce="%s">const csrf="%s";</script>`, nonce, nonce)
				case "/exit":
					exits.Add(1)
					if !accepted {
						http.Error(w, "Busy", http.StatusBadRequest)
						return
					}
					fmt.Fprint(w, `{"ok":true}`)
				}
			}))
			defer server.Close()
			ctx, cancel := context.WithTimeout(context.Background(), 800*time.Millisecond)
			defer cancel()
			err := stopForInstallAt(ctx, server.Listener.Addr().String())
			if err == nil || exits.Load() != 1 {
				t.Fatal("must fail without confirmed port release")
			}
		})
	}
}

func TestInstallerStopOnlyLoopback(t *testing.T) {
	if stopForInstallAt(context.Background(), "localhost:18765") == nil ||
		stopForInstallAt(context.Background(), "192.0.2.1:18765") == nil {
		t.Fatal("must reject nonliteral loopback")
	}
	if present, err := checkForInstallAt(context.Background(), "localhost:18765"); err == nil || present {
		t.Fatal("check must reject nonliteral loopback")
	}
}

func TestInstallerCheckVerifiedAgentReadOnly(t *testing.T) {
	nonce := strings.Repeat("c", 64)
	var health, html, unexpected atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.Header.Get("X-CSRF-Token") != "" {
			unexpected.Add(1)
			http.Error(w, "unexpected request", http.StatusBadRequest)
			return
		}
		switch r.URL.Path {
		case "/health":
			health.Add(1)
			fmt.Fprint(w, `{"agent":"swimtab-live-info-v1"}`)
		case "/":
			html.Add(1)
			w.Header().Set("Content-Security-Policy", "script-src 'nonce-"+nonce+"'")
			fmt.Fprintf(w, `<title>SwimTab Sync</title><script nonce="%s">const csrf="%s";</script>`, nonce, nonce)
		default:
			unexpected.Add(1)
			http.NotFound(w, r)
		}
	}))
	defer server.Close()
	present, err := checkForInstallAt(context.Background(), server.Listener.Addr().String())
	if err != nil || !present || health.Load() != 1 || html.Load() != 1 || unexpected.Load() != 0 {
		t.Fatalf("check was not a successful read-only probe: present=%v err=%v health=%d html=%d unexpected=%d",
			present, err, health.Load(), html.Load(), unexpected.Load())
	}
}

func TestInstallerCheckCancelledContext(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if present, err := checkForInstallAt(ctx, "127.0.0.1:1"); err == nil || present {
		t.Fatal("cancellation is not proof of absence")
	}
}

func TestInstallerStopActualAgentHandler(t *testing.T) {
	var server *httptest.Server
	var exits atomic.Int32
	a, err := newAgent(defaultSource, agentDeps{}, func() {
		exits.Add(1)
		go server.Close()
	})
	if err != nil {
		t.Fatal(err)
	}
	server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// The production handler deliberately requires the fixed UI address.
		// Translate only after verifying the isolated client's actual headers.
		if r.Host != server.Listener.Addr().String() {
			t.Error("unexpected host")
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		if r.Method == http.MethodPost {
			if r.Header.Get("Origin") != server.URL {
				t.Error("unexpected origin")
				http.Error(w, "Forbidden", http.StatusForbidden)
				return
			}
			r.Header.Set("Origin", "http://"+uiAddress)
		}
		r.Host = uiAddress
		a.ServeHTTP(w, r)
	}))
	defer server.Close()
	if present, err := checkForInstallAt(context.Background(), server.Listener.Addr().String()); err != nil || !present || exits.Load() != 0 {
		t.Fatalf("actual handler read-only probe failed: present=%v err=%v exits=%d", present, err, exits.Load())
	}
	if err := stopForInstallAt(context.Background(), server.Listener.Addr().String()); err != nil {
		t.Fatal(err)
	}
	if exits.Load() != 1 {
		t.Fatal("actual handler did not exit exactly once")
	}
}
