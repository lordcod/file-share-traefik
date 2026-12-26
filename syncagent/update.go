package main

// SwimTab Sync installer updater. Only stable, numeric versioned releases of
// the hardcoded official repository are considered. No caller-supplied URL,
// unauthenticated checksum, custom CA, insecure TLS or portable EXE overwrite.

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Inject with -ldflags '-X main.agentVersion=0.3.0' when packaging releases.
// The version embedded into the Go EXE MUST equal the Inno AppVersion.
var agentVersion = "0.3.0"

const (
	updateReleasesAPI         = "https://api.github.com/repos/lordcod/file-share-traefik/releases?per_page=100"
	updateDownloadBase        = "https://github.com/lordcod/file-share-traefik/releases/download/"
	updateTagPrefix           = "swimtab-sync-v"
	updateSetupName           = "SwimTab-Sync-Setup.exe"
	updateMaximumBytes  int64 = 128 << 20
	updateMetadataLimit int64 = 4 << 20
)

var (
	ErrUpdateNotInstalled = errors.New("обновление доступно только установленному SwimTab Sync для Windows")
	ErrUpdateNotApproved  = errors.New("для установки обновления требуется явное подтверждение")
	ErrUpdateBusy         = errors.New("обновление невозможно во время синхронизации или подключения")
	ErrUpdateInvalid      = errors.New("не удалось проверить подлинность обновления SwimTab Sync")
	versionPattern        = regexp.MustCompile(`^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$`)
	updateDigestPattern   = regexp.MustCompile(`^sha256:([0-9a-f]{64})$`)
)

// UpdateInfo contains only the release evidence, never a caller-controlled
// download URL. DownloadVerifiedUpdate re-fetches official metadata before
// using it, so a client cannot substitute arbitrary URL/digest values.
type UpdateInfo struct {
	Version string
	Tag     string
	SHA256  string
	Size    int64
}

// VerifiedUpdate refers to a SHA-256-checked setup in a private temp folder.
// Its path and digest are intentionally unexported: UI requests never choose
// an executable to run. The file is rehashed before launching the installer.
type VerifiedUpdate struct {
	Version string
	path    string
	dir     string
	hash    string
	size    int64
}

type githubUpdateRelease struct {
	TagName    string `json:"tag_name"`
	Draft      bool   `json:"draft"`
	Prerelease bool   `json:"prerelease"`
	Assets     []struct {
		Name               string `json:"name"`
		State              string `json:"state"`
		Digest             string `json:"digest"`
		BrowserDownloadURL string `json:"browser_download_url"`
		Size               int64  `json:"size"`
	} `json:"assets"`
}

type updateSemver [3]uint64

func parseUpdateSemver(raw string) (updateSemver, bool) {
	parts := versionPattern.FindStringSubmatch(raw)
	if parts == nil {
		return updateSemver{}, false
	}
	var result updateSemver
	for i := 0; i < 3; i++ {
		n, err := strconv.ParseUint(parts[i+1], 10, 64)
		if err != nil {
			return updateSemver{}, false
		}
		result[i] = n
	}
	return result, true
}

func compareUpdateVersions(a, b updateSemver) int {
	for i := 0; i < 3; i++ {
		if a[i] < b[i] {
			return -1
		}
		if a[i] > b[i] {
			return 1
		}
	}
	return 0
}

func updateAssetURL(tag string) string {
	return updateDownloadBase + tag + "/" + updateSetupName
}

// The metadata URL and initial download URL are fixed by the executable.
// GitHub download redirects may only go to GitHub's dedicated release-asset
// CDN hosts. Redirects from the API, cross-host redirects to arbitrary sites,
// non-TLS URLs, userinfo, nonstandard ports and redirect loops are rejected.
func checkUpdateRedirect(next *http.Request, via []*http.Request) error {
	if len(via) == 0 || len(via) > 3 || next == nil || next.URL == nil {
		return ErrUpdateInvalid
	}
	initial := via[0].URL
	if initial == nil || initial.Scheme != "https" || initial.Hostname() != "github.com" ||
		!strings.HasPrefix(initial.Path, "/lordcod/file-share-traefik/releases/download/") {
		return ErrUpdateInvalid // Metadata responses must never redirect.
	}
	u := next.URL
	if u.Scheme != "https" || u.User != nil || u.Fragment != "" ||
		(u.Port() != "" && u.Port() != "443") || u.Opaque != "" {
		return ErrUpdateInvalid
	}
	switch u.Hostname() {
	case "release-assets.githubusercontent.com", "objects.githubusercontent.com":
		return nil
	default:
		return ErrUpdateInvalid
	}
}

func newUpdateHTTPClient() *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.TLSClientConfig = nil // Native trusted system roots; never InsecureSkipVerify.
	transport.DisableCompression = true
	transport.ResponseHeaderTimeout = 20 * time.Second
	return &http.Client{Transport: transport, Timeout: 3 * time.Minute, CheckRedirect: checkUpdateRedirect}
}

// Only used by synthetic tests to intercept the two official HTTPS URLs.
// Production has no configurable repository, scheme or host.
func newUpdateHTTPClientWithTransport(rt http.RoundTripper) *http.Client {
	return &http.Client{Transport: rt, Timeout: 3 * time.Minute, CheckRedirect: checkUpdateRedirect}
}

func checkOfficialUpdate(ctx context.Context, client *http.Client) (*UpdateInfo, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	current, ok := parseUpdateSemver(agentVersion)
	if !ok || client == nil {
		return nil, ErrUpdateInvalid
	}
	checkCtx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(checkCtx, http.MethodGet, updateReleasesAPI, nil)
	if err != nil {
		return nil, ErrUpdateInvalid
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", "2022-11-28")
	req.Header.Set("User-Agent", "SwimTab-Sync-Updater/"+agentVersion)
	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("не удалось проверить выпуски SwimTab Sync: %w", ErrUpdateInvalid)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK || resp.ContentLength > updateMetadataLimit {
		return nil, ErrUpdateInvalid
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, updateMetadataLimit+1))
	if err != nil || int64(len(raw)) > updateMetadataLimit {
		return nil, ErrUpdateInvalid
	}
	var releases []githubUpdateRelease
	if err := json.Unmarshal(raw, &releases); err != nil || releases == nil {
		return nil, ErrUpdateInvalid
	}
	var newest *githubUpdateRelease
	var newestVersion updateSemver
	for i := range releases {
		release := &releases[i]
		if release.Draft || release.Prerelease || !strings.HasPrefix(release.TagName, updateTagPrefix) {
			continue
		}
		version, valid := parseUpdateSemver(strings.TrimPrefix(release.TagName, updateTagPrefix))
		if !valid || compareUpdateVersions(version, current) <= 0 {
			continue
		}
		if newest == nil || compareUpdateVersions(version, newestVersion) > 0 {
			newest, newestVersion = release, version
		} else if compareUpdateVersions(version, newestVersion) == 0 {
			return nil, ErrUpdateInvalid // duplicate highest-version release
		}
	}
	if newest == nil {
		return nil, nil
	}
	var info *UpdateInfo
	for _, asset := range newest.Assets {
		if asset.Name != updateSetupName {
			continue
		}
		// An incomplete, renamed or duplicated Setup is not an update.
		if info != nil || asset.State != "uploaded" || asset.Size <= 0 || asset.Size > updateMaximumBytes ||
			!updateDigestPattern.MatchString(asset.Digest) || asset.BrowserDownloadURL != updateAssetURL(newest.TagName) {
			return nil, ErrUpdateInvalid
		}
		info = &UpdateInfo{
			Version: strings.TrimPrefix(newest.TagName, updateTagPrefix), Tag: newest.TagName,
			SHA256: strings.TrimPrefix(asset.Digest, "sha256:"), Size: asset.Size,
		}
	}
	if info == nil {
		return nil, ErrUpdateInvalid
	}
	return info, nil
}

// CheckUpdate checks only official stable GitHub releases and does not change
// local state. A portable EXE must be installed through the normal installer
// before it becomes eligible for in-app upgrades.
func CheckUpdate(ctx context.Context) (*UpdateInfo, error) {
	if !UpdateInstalled() {
		return nil, ErrUpdateNotInstalled
	}
	client := newUpdateHTTPClient()
	defer client.CloseIdleConnections()
	return checkOfficialUpdate(ctx, client)
}

func sameUpdateInfo(a, b UpdateInfo) bool {
	return a.Version == b.Version && a.Tag == b.Tag && a.Size == b.Size &&
		a.SHA256 == b.SHA256 && a.Tag == updateTagPrefix+a.Version &&
		a.Size > 0 && a.Size <= updateMaximumBytes &&
		updateDigestPattern.MatchString("sha256:"+a.SHA256)
}

func downloadOfficialUpdate(ctx context.Context, client *http.Client, info UpdateInfo) (VerifiedUpdate, error) {
	if client == nil || ctx.Err() != nil || !sameUpdateInfo(info, info) {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	// This fresh authenticated metadata read pins the download to a real GitHub
	// asset even when an UpdateInfo was stored between periodic UI checks.
	latest, err := checkOfficialUpdate(ctx, client)
	if err != nil || latest == nil || !sameUpdateInfo(info, *latest) {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	downloadURL := updateAssetURL(info.Tag) // NEVER use a URL from UI or a release body.
	u, err := url.Parse(downloadURL)
	if err != nil {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	if u.Scheme != "https" || u.Host != "github.com" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, downloadURL, nil)
	if err != nil {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	req.Header.Set("Accept", "application/octet-stream")
	req.Header.Set("Accept-Encoding", "identity")
	req.Header.Set("User-Agent", "SwimTab-Sync-Updater/"+agentVersion)
	resp, err := client.Do(req)
	if err != nil {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK || (resp.ContentLength >= 0 && resp.ContentLength != info.Size) ||
		resp.Uncompressed {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	dir, err := os.MkdirTemp("", "swimtab-sync-update-")
	if err != nil {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	remove := true
	defer func() {
		if remove {
			_ = os.RemoveAll(dir) // only our freshly created empty/temp directory
		}
	}()
	if err := os.Chmod(dir, 0700); err != nil {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	path := filepath.Join(dir, updateSetupName)
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	h := sha256.New()
	written, copyErr := io.Copy(io.MultiWriter(f, h), io.LimitReader(resp.Body, info.Size+1))
	syncErr := f.Sync()
	closeErr := f.Close()
	if copyErr != nil || syncErr != nil || closeErr != nil || written != info.Size ||
		subtle.ConstantTimeCompare([]byte(hex.EncodeToString(h.Sum(nil))), []byte(info.SHA256)) != 1 {
		return VerifiedUpdate{}, ErrUpdateInvalid
	}
	pkg := VerifiedUpdate{Version: info.Version, path: path, dir: dir, hash: info.SHA256, size: info.Size}
	if err := verifyDownloadedSetup(pkg); err != nil {
		return VerifiedUpdate{}, err
	}
	remove = false
	return pkg, nil
}

// DownloadVerifiedUpdate downloads a validated, bounded installer to private
// temp storage after rechecking the release's official SHA-256 metadata.
func DownloadVerifiedUpdate(ctx context.Context, info UpdateInfo) (VerifiedUpdate, error) {
	if !UpdateInstalled() {
		return VerifiedUpdate{}, ErrUpdateNotInstalled
	}
	client := newUpdateHTTPClient()
	defer client.CloseIdleConnections()
	return downloadOfficialUpdate(ctx, client, info)
}

func updatePackagePathValid(pkg VerifiedUpdate) bool {
	if pkg.dir == "" || pkg.path == "" || filepath.Base(pkg.path) != updateSetupName ||
		filepath.Dir(pkg.path) != pkg.dir || pkg.size <= 0 || pkg.size > updateMaximumBytes ||
		!updateDigestPattern.MatchString("sha256:"+pkg.hash) {
		return false
	}
	temp, err := filepath.Abs(os.TempDir())
	if err != nil {
		return false
	}
	dir, err := filepath.Abs(pkg.dir)
	if err != nil {
		return false
	}
	rel, err := filepath.Rel(temp, dir)
	return err == nil && filepath.Dir(rel) == "." && strings.HasPrefix(rel, "swimtab-sync-update-") && rel != "."
}

func verifyDownloadedSetup(pkg VerifiedUpdate) error {
	if !updatePackagePathValid(pkg) {
		return ErrUpdateInvalid
	}
	info, err := os.Lstat(pkg.path)
	if err != nil || !info.Mode().IsRegular() || info.Size() != pkg.size {
		return ErrUpdateInvalid
	}
	f, err := os.Open(pkg.path)
	if err != nil {
		return ErrUpdateInvalid
	}
	defer f.Close()
	var magic [2]byte
	if _, err := io.ReadFull(f, magic[:]); err != nil || string(magic[:]) != "MZ" {
		return ErrUpdateInvalid
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return ErrUpdateInvalid
	}
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, pkg.size+1))
	if err != nil || n != pkg.size || subtle.ConstantTimeCompare([]byte(hex.EncodeToString(h.Sum(nil))), []byte(pkg.hash)) != 1 {
		return ErrUpdateInvalid
	}
	return nil
}

// Cleanup removes only an updater-owned temporary package. Never call WHILE
// its installer runs: Windows must keep the EXE available until Inno exits.
func (pkg VerifiedUpdate) Cleanup() error {
	if !updatePackagePathValid(pkg) {
		return ErrUpdateInvalid
	}
	if err := os.Remove(pkg.path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return os.Remove(pkg.dir)
}

// InstallVerifiedUpdate is the only executable-launch path. It must be called
// after explicit user confirmation or a previously saved auto-update opt-in;
// the background update check itself must NEVER launch an installer. It
// ensures the app is installed, not actively synchronizing, and the private
// downloaded installer is still intact. Installer-stop has separate consent
// only for this idle/confirmed case and preserves saved DPAPI pairing.
func InstallVerifiedUpdate(ctx context.Context, a *agent, pkg VerifiedUpdate, confirmed bool) error {
	return installVerifiedUpdateWith(ctx, a, pkg, confirmed, UpdateInstalled, launchVerifiedUpdateInstaller)
}

// Test seam for safety verification; only package-internal code can replace
// these functions, and production always uses the fixed installed-app check
// and the Windows detached Inno launcher.
func installVerifiedUpdateWith(ctx context.Context, a *agent, pkg VerifiedUpdate, confirmed bool,
	installed func() bool, launch func(context.Context, string) error) error {
	if !confirmed {
		return ErrUpdateNotApproved
	}
	if ctx.Err() != nil {
		return ctx.Err()
	}
	if installed == nil || !installed() {
		return ErrUpdateNotInstalled
	}
	current, valid := parseUpdateSemver(agentVersion)
	latest, latestValid := parseUpdateSemver(pkg.Version)
	if !valid || !latestValid || compareUpdateVersions(latest, current) <= 0 {
		return ErrUpdateInvalid
	}
	if err := verifyDownloadedSetup(pkg); err != nil {
		return err
	}
	if a == nil {
		return ErrUpdateBusy
	}
	a.mu.Lock()
	if a.updating || a.activeLocked() || a.state.Connecting || a.state.GlobalKeyChecking ||
		a.pendingTicket != "" || !updateIdlePhase(a.state.Phase) {
		a.mu.Unlock()
		return ErrUpdateBusy
	}
	// This explicit reservation is observed by every Start, detect, connect,
	// watcher and key-check path. Unlike Connecting, it does not block the
	// installer's authenticated /exit call, allowing safe self-replacement.
	previousMessage := a.state.Message
	a.updating = true
	a.state.Message = "Установка подтверждённого обновления SwimTab Sync..."
	a.mu.Unlock()

	err := launch(ctx, pkg.path)
	a.mu.Lock()
	a.updating = false
	if err != nil {
		a.state.Message = previousMessage
		a.mu.Unlock()
		return err
	}
	a.state.Message = "Установка обновления завершена. SwimTab Sync перезапускается."
	a.mu.Unlock()
	// cmd.Run has returned: the Inno installer has finished accessing its
	// package, so cleanup is now safe. If the old process already exited, the
	// OS can reclaim the private temporary directory later instead.
	_ = pkg.Cleanup()
	return nil
}

func updateIdlePhase(phase string) bool {
	switch phase {
	case "idle", "ready", "unavailable", "blocked", "failed", "stopped":
		return true
	}
	return false
}
