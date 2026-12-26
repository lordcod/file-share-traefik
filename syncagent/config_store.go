package main

import (
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
)

type pairing struct {
	Source        string
	PublicationID string
	Identity      MeetIdentity
	Token         string
	GlobalID      string `json:",omitempty"`
	Resume        bool
}

func (p pairing) valid() bool {
	base, err := validateBase(p.Source)
	// Prior versions stored a session-specific Anchor and Fingerprint. Keep
	// those fields when loading older DPAPI files, but do not require them for
	// new pairings: sessions and programme identifiers can be renumbered.
	return err == nil && base == p.Source && p.PublicationID != "" &&
		((p.GlobalID == "" && tokenPattern.MatchString(p.Token)) ||
			(p.Token == "" && globalIDPattern.MatchString(p.GlobalID))) && normalizeText(p.Identity.Name) != "" &&
		len(p.Identity.Dates) > 0
}

type pairingStore interface {
	Load() (*pairing, error)
	Save(pairing) error
	Clear() error
}
type configStore struct {
	path               string
	protect, unprotect func([]byte) ([]byte, error)
}

type globalCredential struct {
	Manual                bool
	ManualID, ManualTitle string
	ManualMeet            MeetIdentity
	Source                string
	Username              string
	Token                 string
	ID                    string
}

func (g globalCredential) valid() bool {
	return tokenPattern.MatchString(g.Token) && globalIDPattern.MatchString(g.ID)
}

type globalKeyStore interface {
	Load() (*globalCredential, error)
	Save(globalCredential) error
	Clear() error
}

type globalConfigStore struct{ configStore }

func (s globalConfigStore) Load() (*globalCredential, error) {
	plain, err := s.loadPlain()
	if err != nil || plain == nil {
		return nil, err
	}
	defer clear(plain)
	var g globalCredential
	if json.Unmarshal(plain, &g) != nil || !g.valid() {
		return nil, errors.New("invalid global credential")
	}
	return &g, nil
}

func (s globalConfigStore) Save(g globalCredential) error {
	if !g.valid() {
		return errors.New("invalid global credential")
	}
	return s.saveValue(g)
}

func (s configStore) Load() (*pairing, error) {
	plain, err := s.loadPlain()
	if err != nil || plain == nil {
		return nil, err
	}
	defer clear(plain)
	var p pairing
	if json.Unmarshal(plain, &p) != nil || !p.valid() {
		return nil, errors.New("invalid pairing")
	}
	return &p, nil
}

func (s configStore) loadPlain() ([]byte, error) {
	f, err := os.Open(s.path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer f.Close()
	encrypted, err := io.ReadAll(io.LimitReader(f, 1<<20+1))
	if err != nil || len(encrypted) > 1<<20 {
		return nil, errors.New("invalid pairing file")
	}
	plain, err := s.unprotect(encrypted)
	if err != nil {
		return nil, errors.New("cannot decrypt pairing")
	}
	return plain, nil
}
func (s configStore) Save(p pairing) error {
	if !p.valid() {
		return errors.New("invalid pairing")
	}
	return s.saveValue(p)
}

func (s configStore) saveValue(value any) error {
	plain, err := json.Marshal(value)
	if err != nil {
		return err
	}
	defer clear(plain)
	encrypted, err := s.protect(plain)
	if err != nil {
		return err
	}
	if err = os.MkdirAll(filepath.Dir(s.path), 0700); err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(s.path), "pairing-*.tmp")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(encrypted); err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), s.path)
}
func (s configStore) Clear() error {
	err := os.Remove(s.path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}
