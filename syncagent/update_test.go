package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

type updateTransportFunc func(*http.Request) (*http.Response, error)

func (fn updateTransportFunc) RoundTrip(req *http.Request) (*http.Response, error) {
	return fn(req)
}

func syntheticUpdateResponse(code int, data []byte, location string) *http.Response {
	h := make(http.Header)
	if location != "" {
		h.Set("Location", location)
	}
	return &http.Response{StatusCode: code, Header: h, Body: io.NopCloser(bytes.NewReader(data)), ContentLength: int64(len(data))}
}

func syntheticUpdateDigest(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func syntheticRelease(tag string, exe []byte) map[string]any {
	return map[string]any{
		"tag_name": tag, "draft": false, "prerelease": false,
		"assets": []map[string]any{{
			"name": updateSetupName, "state": "uploaded", "size": len(exe),
			"digest":               "sha256:" + syntheticUpdateDigest(exe),
			"browser_download_url": updateAssetURL(tag),
		}},
	}
}

func syntheticReleaseJSON(releases ...map[string]any) []byte {
	data, err := json.Marshal(releases)
	if err != nil {
		panic(err)
	}
	return data
}

func syntheticUpdateClient(t *testing.T, metadata, exe []byte, redirect string) (*http.Client, *atomic.Int32) {
	t.Helper()
	count := &atomic.Int32{}
	client := newUpdateHTTPClientWithTransport(updateTransportFunc(func(req *http.Request) (*http.Response, error) {
		count.Add(1)
		if req.Method != http.MethodGet || req.URL.Scheme != "https" || req.URL.User != nil {
			t.Errorf("updater attempted an unsafe request")
			return syntheticUpdateResponse(400, nil, ""), nil
		}
		switch req.URL.String() {
		case updateReleasesAPI:
			return syntheticUpdateResponse(200, metadata, ""), nil
		case updateAssetURL("swimtab-sync-v99.2.7"):
			if redirect != "" {
				return syntheticUpdateResponse(http.StatusFound, nil, redirect), nil
			}
			return syntheticUpdateResponse(http.StatusOK, exe, ""), nil
		default:
			if req.URL.Hostname() == "release-assets.githubusercontent.com" || req.URL.Hostname() == "objects.githubusercontent.com" {
				return syntheticUpdateResponse(http.StatusOK, exe, ""), nil
			}
			t.Errorf("unexpected or untrusted updater URL: %s", req.URL.Hostname())
			return syntheticUpdateResponse(400, nil, ""), nil
		}
	}))
	return client, count
}

func TestUpdateStrictNumericSemverAndOrdering(t *testing.T) {
	for _, text := range []string{"", "v0.2.6", "0.2", "0.2.6-rc1", "0.2.6+build", "0.02.6", "01.0.0", "0.2.-1", "0.2.6 ", "0.2.6.1", "999999999999999999999999.0.0"} {
		if _, ok := parseUpdateSemver(text); ok {
			t.Errorf("invalid semver accepted: %q", text)
		}
	}
	for _, text := range []string{"0.2.6", "0.2.7", "10.20.300", "0.0.0"} {
		if _, ok := parseUpdateSemver(text); !ok {
			t.Errorf("valid numeric version rejected: %q", text)
		}
	}
	a, _ := parseUpdateSemver("0.2.10")
	b, _ := parseUpdateSemver("0.2.9")
	c, _ := parseUpdateSemver("1.0.0")
	if compareUpdateVersions(a, b) <= 0 || compareUpdateVersions(a, c) >= 0 || compareUpdateVersions(b, b) != 0 {
		t.Fatal("numeric semver compare is lexicographic or incorrect")
	}
}

func TestUpdateOnlyOfficialStableTaggedReleases(t *testing.T) {
	exe := []byte("MZfake-install-payload")
	metadata := syntheticReleaseJSON(
		syntheticRelease("swimtab-sync-v99.2.7", exe),
		syntheticRelease("v123.0.0", exe),
		syntheticRelease("swimtab-sync-v99.2.11-rc1", exe),
		syntheticRelease("swimtab-sync-v99.2.10", exe),
	)
	client, requests := syntheticUpdateClient(t, metadata, exe, "")
	got, err := checkOfficialUpdate(context.Background(), client)
	if err != nil || got == nil || got.Version != "99.2.10" || got.Tag != "swimtab-sync-v99.2.10" ||
		got.SHA256 != syntheticUpdateDigest(exe) || got.Size != int64(len(exe)) || requests.Load() != 1 {
		t.Fatalf("newest verified stable release wasn't selected: %+v %v", got, err)
	}
	noNew := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v0.2.5", exe))
	client, _ = syntheticUpdateClient(t, noNew, exe, "")
	got, err = checkOfficialUpdate(context.Background(), client)
	if err != nil || got != nil {
		t.Fatalf("older release is not an update: %+v %v", got, err)
	}
	pre := syntheticRelease("swimtab-sync-v999.0.0", exe)
	pre["prerelease"] = true
	client, _ = syntheticUpdateClient(t, syntheticReleaseJSON(pre), exe, "")
	got, err = checkOfficialUpdate(context.Background(), client)
	if err != nil || got != nil {
		t.Fatalf("prerelease must never be shown: %+v %v", got, err)
	}
}

func TestUpdateRejectsMissingDigestWrongURLAndOversizedAsset(t *testing.T) {
	exe := []byte("MZfake")
	for name, mutate := range map[string]func(map[string]any){
		"digest-missing": func(r map[string]any) { r["assets"].([]map[string]any)[0]["digest"] = "" },
		"digest-malformed": func(r map[string]any) {
			r["assets"].([]map[string]any)[0]["digest"] = "sha256:" + strings.Repeat("q", 64)
		},
		"digest-wrong-algorithm": func(r map[string]any) {
			r["assets"].([]map[string]any)[0]["digest"] = "sha1:" + strings.Repeat("a", 64)
		},
		"asset-replaced": func(r map[string]any) { r["assets"].([]map[string]any)[0]["name"] = "Other-Setup.exe" },
		"wrong-repo": func(r map[string]any) {
			r["assets"].([]map[string]any)[0]["browser_download_url"] = "https://evil.example/installer.exe"
		},
		"wrong-tag": func(r map[string]any) {
			r["assets"].([]map[string]any)[0]["browser_download_url"] = updateAssetURL("swimtab-sync-v0.2.999")
		},
		"oversized":    func(r map[string]any) { r["assets"].([]map[string]any)[0]["size"] = updateMaximumBytes + 1 },
		"zero":         func(r map[string]any) { r["assets"].([]map[string]any)[0]["size"] = 0 },
		"not-uploaded": func(r map[string]any) { r["assets"].([]map[string]any)[0]["state"] = "starter" },
		"duplicate-setup": func(r map[string]any) {
			assets := r["assets"].([]map[string]any)
			r["assets"] = append(assets, assets[0])
		},
	} {
		t.Run(name, func(t *testing.T) {
			candidate := syntheticRelease("swimtab-sync-v99.2.7", exe)
			mutate(candidate)
			client, _ := syntheticUpdateClient(t, syntheticReleaseJSON(candidate), exe, "")
			info, err := checkOfficialUpdate(context.Background(), client)
			if !errors.Is(err, ErrUpdateInvalid) || info != nil {
				t.Fatalf("unsafe release was accepted: %+v %v", info, err)
			}
		})
	}
}

func TestUpdateDownloadBoundedPrivateAndHashVerified(t *testing.T) {
	exe := []byte("MZthis is a synthetic setup, never executable")
	metadata := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v99.2.7", exe))
	client, requests := syntheticUpdateClient(t, metadata, exe, "https://release-assets.githubusercontent.com/github-production-release-asset/1/asset?token=fake")
	info, err := checkOfficialUpdate(context.Background(), client)
	if err != nil || info == nil {
		t.Fatalf("update metadata invalid: %v", err)
	}
	pkg, err := downloadOfficialUpdate(context.Background(), client, *info)
	if err != nil {
		t.Fatalf("official setup rejected: %v", err)
	}
	defer pkg.Cleanup()
	if requests.Load() != 4 || pkg.Version != "99.2.7" || !strings.HasPrefix(pkg.dir, os.TempDir()) ||
		pkg.path != filepath.Join(pkg.dir, updateSetupName) {
		t.Fatalf("unexpected temp destination/download count: %+v (%d)", pkg, requests.Load())
	}
	if got, err := os.ReadFile(pkg.path); err != nil || !bytes.Equal(got, exe) {
		t.Fatalf("download contents changed: %v", err)
	}
	if err := verifyDownloadedSetup(pkg); err != nil {
		t.Fatalf("verified package unexpectedly rejected: %v", err)
	}
	if err := os.WriteFile(pkg.path, []byte("MZtampered"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := verifyDownloadedSetup(pkg); !errors.Is(err, ErrUpdateInvalid) {
		t.Fatal("modified setup passed rehash before installer execution")
	}
}

func TestUpdateNoUntrustedRedirectOrHTTPDowngrade(t *testing.T) {
	exe := []byte("MZfake")
	metadata := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v99.2.7", exe))
	for _, bad := range []string{
		"http://release-assets.githubusercontent.com/github-production-release-asset/1/data",
		"https://evil.example/installer.exe",
		"https://github.com/other-owner/other-repo/releases/download/v1/evil.exe",
		"https://release-assets.githubusercontent.com:8443/github-production-release-asset/1/data",
		"https://release-assets.githubusercontent.com/github-production-release-asset/1/data#fragment",
	} {
		t.Run(bad, func(t *testing.T) {
			client, requests := syntheticUpdateClient(t, metadata, exe, bad)
			info, err := checkOfficialUpdate(context.Background(), client)
			if err != nil || info == nil {
				t.Fatal(err)
			}
			pkg, err := downloadOfficialUpdate(context.Background(), client, *info)
			if pkg.path != "" || !errors.Is(err, ErrUpdateInvalid) || requests.Load() != 3 {
				t.Fatalf("redirect attack accepted or followed: %v count=%d", err, requests.Load())
			}
		})
	}
	client := newUpdateHTTPClientWithTransport(updateTransportFunc(func(*http.Request) (*http.Response, error) {
		return syntheticUpdateResponse(http.StatusFound, nil, "https://release-assets.githubusercontent.com/foo"), nil
	}))
	if got, err := checkOfficialUpdate(context.Background(), client); got != nil || !errors.Is(err, ErrUpdateInvalid) {
		t.Fatalf("metadata redirected off official API: %+v %v", got, err)
	}
}

func TestUpdateDoesNotTrustInfoSuppliedByUI(t *testing.T) {
	exe := []byte("MZfake")
	metadata := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v99.2.7", exe))
	client, requests := syntheticUpdateClient(t, metadata, exe, "")
	info, err := checkOfficialUpdate(context.Background(), client)
	if err != nil || info == nil {
		t.Fatal(err)
	}
	info.SHA256 = strings.Repeat("e", 64)
	if pkg, err := downloadOfficialUpdate(context.Background(), client, *info); pkg.path != "" ||
		!errors.Is(err, ErrUpdateInvalid) || requests.Load() != 2 {
		t.Fatalf("untrusted SHA accepted: %+v %v", pkg, err)
	}
}

func TestUpdateRejectsTruncatedAndTamperedPayload(t *testing.T) {
	good := []byte("MZsource-setup")
	metadata := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v99.2.7", good))
	for name, body := range map[string][]byte{
		"truncated":   good[:len(good)-1],
		"mismatch":    []byte("MZevil-exe-1"),
		"oversize":    append(append([]byte{}, good...), 'X'),
		"wrong-magic": append([]byte("XX"), good[2:]...),
	} {
		t.Run(name, func(t *testing.T) {
			client, _ := syntheticUpdateClient(t, metadata, body, "")
			info, err := checkOfficialUpdate(context.Background(), client)
			if err != nil || info == nil {
				t.Fatal(err)
			}
			pkg, err := downloadOfficialUpdate(context.Background(), client, *info)
			if pkg.path != "" || !errors.Is(err, ErrUpdateInvalid) {
				t.Fatalf("bad binary accepted: %+v %v", pkg, err)
			}
		})
	}
}

func TestUpdateInstallRequiresConsentAndIdleAgent(t *testing.T) {
	exe := []byte("MZfake-setup")
	metadata := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v99.2.7", exe))
	client, _ := syntheticUpdateClient(t, metadata, exe, "")
	info, err := checkOfficialUpdate(context.Background(), client)
	if err != nil {
		t.Fatal(err)
	}
	pkg, err := downloadOfficialUpdate(context.Background(), client, *info)
	if err != nil {
		t.Fatal(err)
	}
	defer pkg.Cleanup()
	var launches atomic.Int32
	var a *agent
	launch := func(_ context.Context, path string) error {
		if path != pkg.path {
			t.Fatal("launched unknown external executable")
		}
		if !a.snapshot().Updating || a.snapshot().Phase != "ready" || a.snapshot().Connecting {
			t.Fatal("updater must guard Start without blocking the installer's /exit")
		}
		if err := a.startWithOptions("pub", "", false, false); err == nil {
			t.Fatal("new Start raced with updater while installer is running")
		}
		launches.Add(1)
		return nil
	}
	a, err = newAgent(defaultSource, agentDeps{}, nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := installVerifiedUpdateWith(context.Background(), a, pkg, false, func() bool { return true }, launch); !errors.Is(err, ErrUpdateNotApproved) {
		t.Fatal("installer launch without explicit consent")
	}
	if err := installVerifiedUpdateWith(context.Background(), a, pkg, true, func() bool { return false }, launch); !errors.Is(err, ErrUpdateNotInstalled) {
		t.Fatal("portable executable allowed installed-updater behavior")
	}
	for _, phase := range []string{"starting", "running", "retry", "detecting", "stopping", "updating"} {
		a.mu.Lock()
		a.state.Phase = phase
		a.mu.Unlock()
		if err := installVerifiedUpdateWith(context.Background(), a, pkg, true, func() bool { return true }, launch); !errors.Is(err, ErrUpdateBusy) {
			t.Errorf("phase %s must block update: %v", phase, err)
		}
	}
	a.mu.Lock()
	a.state.Phase = "idle"
	a.state.Connecting = true
	a.mu.Unlock()
	if err := installVerifiedUpdateWith(context.Background(), a, pkg, true, func() bool { return true }, launch); !errors.Is(err, ErrUpdateBusy) {
		t.Fatal("pending connect must block update")
	}
	a.mu.Lock()
	a.state.Connecting = false
	a.cancel = func() {}
	a.mu.Unlock()
	if err := installVerifiedUpdateWith(context.Background(), a, pkg, true, func() bool { return true }, launch); !errors.Is(err, ErrUpdateBusy) {
		t.Fatal("active sync loop must block update")
	}
	a.mu.Lock()
	a.cancel = nil
	a.state.Phase = "ready"
	a.mu.Unlock()
	if err := installVerifiedUpdateWith(context.Background(), a, pkg, true, func() bool { return true }, launch); err != nil {
		t.Fatal("verified approved idle update rejected: ", err)
	}
	if launches.Load() != 1 {
		t.Fatal("installer launch must happen exactly once")
	}
	a.mu.Lock()
	phase, connecting := a.state.Phase, a.state.Connecting
	a.mu.Unlock()
	if phase != "ready" || connecting || a.snapshot().Updating {
		t.Fatal("finished installer must release updating guard if old app is still alive")
	}
}

func TestUpdateInstallerFailureRestoresIdleState(t *testing.T) {
	exe := []byte("MZfake-setup")
	metadata := syntheticReleaseJSON(syntheticRelease("swimtab-sync-v99.2.7", exe))
	client, _ := syntheticUpdateClient(t, metadata, exe, "")
	info, _ := checkOfficialUpdate(context.Background(), client)
	pkg, err := downloadOfficialUpdate(context.Background(), client, *info)
	if err != nil {
		t.Fatal(err)
	}
	defer pkg.Cleanup()
	a, _ := newAgent(defaultSource, agentDeps{}, nil)
	a.state.Phase, a.state.Message = "idle", "ready"
	err = installVerifiedUpdateWith(context.Background(), a, pkg, true, func() bool { return true },
		func(context.Context, string) error { return errors.New("synthetic launcher error") })
	if err == nil || a.snapshot().Phase != "idle" || a.snapshot().Message != "ready" || a.snapshot().Updating {
		t.Fatal("failed launch left agent unable to operate")
	}
}

func TestUpdateCanceledDoesNotFetchOrLaunch(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	client := newUpdateHTTPClientWithTransport(updateTransportFunc(func(*http.Request) (*http.Response, error) {
		t.Fatal("cancelled operation made a network request")
		return nil, errors.New("unexpected")
	}))
	if info, err := checkOfficialUpdate(ctx, client); info != nil || err == nil {
		t.Fatal("cancelled update check unexpectedly succeeded")
	}
	_, err := downloadOfficialUpdate(ctx, client, UpdateInfo{Version: "99.2.7", Tag: "swimtab-sync-v99.2.7", Size: 1, SHA256: strings.Repeat("0", 64)})
	if err == nil {
		t.Fatal("cancelled download succeeded")
	}
	if updateIdlePhase("starting") || !updateIdlePhase("stopped") {
		t.Fatal("unsafe auto-update phase whitelist")
	}
}
