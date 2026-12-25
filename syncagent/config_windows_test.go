//go:build windows

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDPAPIPairingRoundTrip(t *testing.T) {
	path := filepath.Join(t.TempDir(), "pairing.bin")
	s := configStore{path: path, protect: func(b []byte) ([]byte, error) { return dpapi(b, true) }, unprotect: func(b []byte) ([]byte, error) { return dpapi(b, false) }}
	p := savedFixture()
	if err := s.Save(p); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(raw, []byte(p.Token)) || bytes.Contains(raw, []byte(p.PublicationID)) {
		t.Fatal("plaintext in persisted pairing")
	}
	loaded, err := s.Load()
	if err != nil || loaded.Token != p.Token || !loaded.Resume || !identityEqual(loaded.Identity, p.Identity) {
		t.Fatal("DPAPI roundtrip failed", err)
	}
	p.Resume = false
	if err = s.Save(p); err != nil {
		t.Fatal(err)
	}
	loaded, err = s.Load()
	if err != nil || loaded.Resume {
		t.Fatal("atomic replacement failed", err)
	}
	if err = s.Clear(); err != nil {
		t.Fatal(err)
	}
	loaded, err = s.Load()
	if err != nil || loaded != nil {
		t.Fatal("clear failed", err)
	}
}

func TestDPAPIGlobalCredentialRoundTrip(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "global-key.bin")
	s := globalConfigStore{configStore{path: path, protect: func(b []byte) ([]byte, error) { return dpapi(b, true) }, unprotect: func(b []byte) ([]byte, error) { return dpapi(b, false) }}}
	g := globalCredential{Token: strings.Repeat("g", 43), ID: strings.Repeat("c", 64)}
	if err := s.Save(g); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(path)
	if err != nil || bytes.Contains(raw, []byte(g.Token)) || bytes.Contains(raw, []byte(g.ID)) {
		t.Fatal("global credential not encrypted", err)
	}
	loaded, err := s.Load()
	if err != nil || loaded == nil || *loaded != g {
		t.Fatal("global credential roundtrip failed", err)
	}
	if err := s.Clear(); err != nil {
		t.Fatal(err)
	}
	if loaded, err := s.Load(); err != nil || loaded != nil {
		t.Fatal("global clear failed", err)
	}
}
