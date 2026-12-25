package main

import (
	"errors"
	"strings"
	"testing"
)

const validConnectTicket = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcde"

func TestConnectTicketFixtureHasCanonicalLength(t *testing.T) {
	if len(validConnectTicket) != 43 || !connectTicketPattern.MatchString(validConnectTicket) {
		t.Fatalf("test fixture is not 43 url-safe characters (%d)", len(validConnectTicket))
	}
}

func TestParseConnectURIStrict(t *testing.T) {
	url := "swimtab-sync://connect?ticket=" + validConnectTicket
	got, err := ParseConnectURI(url)
	if err != nil || got != validConnectTicket {
		t.Fatalf("valid ticket rejected: %v", err)
	}
	for _, raw := range []string{
		"", "swimtab-sync://connect",
		"swimtab-sync://connect?ticket=",
		"swimtab-sync://connect?ticket=" + validConnectTicket[:42],
		"swimtab-sync://connect?ticket=" + validConnectTicket + "A",
		"swimtab-sync://connect?ticket=" + validConnectTicket + "#fragment",
		"swimtab-sync://connect?ticket=" + validConnectTicket + "&source=x",
		"swimtab-sync://connect?other=x&ticket=" + validConnectTicket,
		"swimtab-sync://Connect?ticket=" + validConnectTicket,
		"swimtab-sync://connect/?ticket=" + validConnectTicket,
		"swimtab-sync:///connect?ticket=" + validConnectTicket,
		"SWIMTAB-SYNC://connect?ticket=" + validConnectTicket,
		"https://connect?ticket=" + validConnectTicket,
		"swimtab-sync://connect?ticket=" + strings.Replace(validConnectTicket, "_", ".", 1),
		"swimtab-sync://connect?ticket=" + strings.Replace(validConnectTicket, "-", "+", 1),
		"swimtab-sync://connect?ticket=" + strings.Replace(validConnectTicket, "_", "%5F", 1),
		"swimtab-sync://connect?ticket= " + validConnectTicket,
		"swimtab-sync://connect?ticket=\"" + validConnectTicket,
		"swimtab-sync://connect?ticket=" + validConnectTicket + "\x00",
		"swimtab-sync://connect?ticket=" + validConnectTicket + "\r\n",
	} {
		got, err := ParseConnectURI(raw)
		if !errors.Is(err, ErrInvalidConnectURI) || got != "" {
			t.Errorf("unexpectedly accepted malformed link: returned ticket length=%d error=%v", len(got), err)
		}
		if err != nil && strings.Contains(err.Error(), validConnectTicket) {
			t.Fatal("raw ticket leaked in parser error")
		}
	}
}

func TestConnectUIURLFragmentOnly(t *testing.T) {
	url, err := ConnectUIURL(validConnectTicket)
	if err != nil || url != "http://127.0.0.1:18765/#connect="+validConnectTicket {
		t.Fatalf("unexpected local browser URL: err=%v", err)
	}
	if strings.Contains(strings.Split(url, "#")[0], validConnectTicket) {
		t.Fatal("one-time ticket present in HTTP request target")
	}
	for _, ticket := range []string{"", "12345", validConnectTicket + "+", validConnectTicket + "#", " " + validConnectTicket} {
		url, err := ConnectUIURL(ticket)
		if url != "" || !errors.Is(err, ErrInvalidConnectURI) {
			t.Error("invalid ticket accepted into browser URL")
		}
	}
}

func TestOpenConnectUIRejectsInvalidWithoutStartingBrowser(t *testing.T) {
	if err := OpenConnectUI("not-a-ticket"); !errors.Is(err, ErrInvalidConnectURI) {
		t.Fatalf("OpenConnectUI must validate before browser launch: %v", err)
	}
}
