package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestSafeValidationMessageAllowlist(t *testing.T) {
	cases := []struct {
		name, body, expected string
	}{
		{"heat conflict", `{"detail":"arbitrary","errors":[{"field":"resources","code":"conflicting_heat_assignment","event":68}]}`, "дистанции №68"},
		{"arbitrary detail is hidden", `{"detail":"PRIVATE_DO_NOT_ECHO"}`, ""},
		{"unrecognized code", `{"errors":[{"field":"resources","code":"some_unknown_code","event":68}]}`, ""},
		{"wrong field", `{"errors":[{"field":"token","code":"conflicting_heat_assignment","event":68}]}`, ""},
		{"out of bounds", `{"errors":[{"field":"resources","code":"conflicting_heat_assignment","event":100001}]}`, ""},
		{"malformed", `{"errors":`, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			message := safeValidationMessage(strings.NewReader(c.body))
			if c.expected == "" {
				if message != "" {
					t.Fatalf("unrecognized server body escaped: %q", message)
				}
			} else if !strings.Contains(message, c.expected) {
				t.Fatalf("missing safe hint %q: %q", c.expected, message)
			}
		})
	}
}

func TestSenderDisplaysOnlyKnown422Error(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.Header.Get("Authorization") != "Bearer local-test-token" {
			t.Errorf("unexpected sender request: %s", r.Method)
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusUnprocessableEntity)
		_, _ = w.Write([]byte(`{"detail":"PRIVATE_DO_NOT_ECHO","errors":[{"field":"resources","code":"conflicting_heat_assignment","event":68}]}`))
	}))
	defer server.Close()
	_, err := newSender(server.URL).Send(context.Background(), "2026/ABC/01", "local-test-token", map[string]json.RawMessage{"/globals": json.RawMessage(`{"name":"Meet"}`)})
	var failure *sendError
	if !errors.As(err, &failure) || failure.code != 422 || failure.retry || !strings.Contains(failure.message, "дистанции №68") {
		t.Fatalf("expected permanent helpful 422, got: %v", err)
	}
	if strings.Contains(failure.message, "PRIVATE_DO_NOT_ECHO") {
		t.Fatal("server private detail leaked into UI")
	}
}
