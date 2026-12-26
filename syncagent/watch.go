package main

import (
	"context"
	"errors"
	"time"
)

const (
	defaultWatchInterval = 15 * time.Second
	defaultWatchTimeout  = 65 * time.Second
)

type WatchOptions struct {
	// Interval is the minimum time between attempts. 0 => 15 seconds.
	Interval time.Duration
	// Timeout bounds an individual discovery attempt. 0 => 65 seconds.
	// The underlying detect method has its own 60-second timeout.
	Timeout time.Duration
	// AllowResume requires saved consent. Manual selections stay pinned.
	AllowResume bool
}

func (o WatchOptions) defaults() WatchOptions {
	if o.Interval <= 0 {
		o.Interval = defaultWatchInterval
	}
	if o.Timeout <= 0 {
		o.Timeout = defaultWatchTimeout
	}
	return o
}

// WatchAgent runs until ctx is canceled. It performs an initial check and
// then rechecks at a bounded interval without opening UI or sending data.
// The active syncLoop already watches an active competition, so this monitor
// intentionally avoids interacting with running/starting/retrying agents.
func WatchAgent(ctx context.Context, a *agent, options WatchOptions) {
	if a == nil {
		return
	}
	opts := options.defaults()
	watchStep(ctx, a, opts)
	timer := time.NewTicker(opts.Interval)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
			watchStep(ctx, a, opts)
		}
	}
}

// watchEligibleLocked is deliberately restrictive. A terminal server error
// (401/409/422), explicit Stop, active session or pending device ticket must
// never be "fixed" by rediscovery, since that could overwrite user intent.
// The meet-switch path from syncLoop uses failed + ErrorCode=0 and clears the
// prior SourceVerified flag; only that failed state is recoverable here.
func watchEligibleLocked(a *agent) (source, phase string, previous MeetIdentity, ok bool) {
	if (a.deps.account != nil && a.global == nil) || a.updating || a.state.GlobalKeyChecking || a.activeLocked() || a.pendingTicket != "" || a.state.Connecting ||
		a.state.Phase == "detecting" {
		return "", "", MeetIdentity{}, false
	}
	phase = a.state.Phase
	switch phase {
	case "idle", "unavailable", "blocked", "ready":
	case "stopped":
		if a.deps.account == nil {
			return "", "", MeetIdentity{}, false
		}
	case "failed":
		if a.state.ErrorCode != 0 || a.state.SourceVerified {
			return "", "", MeetIdentity{}, false
		}
	default: // including "stopped" after explicit Stop
		return "", "", MeetIdentity{}, false
	}
	return a.state.Source, phase, a.identity, true
}

// watchSameDisplay compares descriptive values, not the general meet
// identity. A changed session/date is not a meet switch but should refresh
// catalogue matches and status while idle, without starting publication.
func watchSameDisplay(old, current MeetIdentity) bool {
	if old.Name != current.Name || old.City != current.City ||
		old.Number != current.Number || old.Anchor != current.Anchor ||
		old.Fingerprint != current.Fingerprint {
		return false
	}
	a, b := sortedDateSet(old.Dates), sortedDateSet(current.Dates)
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// watchCanResumeLocked requires positive evidence that *exactly the same*
// previously authorized publication is still present in the catalog. No
// generic title/date candidate, different ID, unarmed config or stale source
// can be used to publish. resumeSaved() performs its own source validation
// again before the first send; Stop disarms that saved config under the lock.
func watchCanResumeLocked(a *agent) bool {
	if a.updating || a.state.GlobalKeyChecking || a.activeLocked() || a.state.Connecting || a.pendingTicket != "" ||
		a.state.Phase != "ready" || !a.state.SourceVerified ||
		!a.state.SourceReady || !a.state.SavedUsable || a.saved == nil ||
		!a.saved.Resume || !a.saved.valid() || a.saved.Source != a.state.Source ||
		!identityEqual(a.saved.Identity, a.identity) ||
		a.state.Selected != a.saved.PublicationID {
		return false
	}
	if a.state.Manual {
		return a.manualTargetLocked() == a.saved.PublicationID
	}
	matches, savedMatches := 0, false
	for _, entry := range a.state.Catalog {
		if normalizeText(entry.Title) == normalizeText(a.identity.Name) &&
			datesOverlap(entry.SessionDates, a.identity.Dates) {
			matches++
			if entry.ID == a.saved.PublicationID {
				savedMatches = true
			}
		}
	}
	// An overlapping title/day alone cannot distinguish multiple catalog
	// publications. Never auto-send with an ambiguous publication mapping.
	return matches == 1 && savedMatches
}

func watchStep(ctx context.Context, a *agent, opts WatchOptions) {
	if ctx.Err() != nil || a == nil {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, opts.defaults().Timeout)
	defer cancel()
	a.mu.Lock()
	source, phase, previous, ok := watchEligibleLocked(a)
	inspect := a.deps.inspect
	account := a.global
	a.mu.Unlock()
	if !ok || source == "" || inspect == nil {
		return
	}

	// "ready" already has a verified public snapshot. Avoid collecting the entire
	// programme while the same competition remains open.
	if (phase == "ready" || phase == "stopped") && inspect != nil {
		current, err := inspect(ctx, source)
		if err == nil && watchSameDisplay(previous, current) {
			// Preserve the visible source and active picker while rechecking ACLs.
			if a.deps.account != nil && account != nil {
				entries, e := a.deps.account.allowedCatalog(ctx, account.Token)
				a.mu.Lock()
				_, latest, meet, still := watchEligibleLocked(a)
				if !still || latest != phase || account != a.global || !watchSameDisplay(previous, meet) {
					a.mu.Unlock()
					return
				}
				if e != nil {
					if errors.Is(e, errSession) {
						a.expireSessionLocked()
					} else {
						a.state.Phase = "unavailable"
						a.state.Message = "Не удалось обновить доступные публикации. Проверим снова."
						a.state.Catalog = nil
						a.state.Selected = ""
						a.state.Matches = nil
						a.state.SourceReady = false
					}
					a.mu.Unlock()
					return
				}
				a.applyCatalogLocked(entries)
				a.mu.Unlock()
			}
			watchResumeIfArmed(ctx, a, opts)
			return
		}
	}

	// The inspect result might have become stale while a device ticket was
	// previewed or Start/Stop was clicked; recheck all guards immediately
	// before stateful detect. detect() itself also rejects an active agent.
	a.mu.Lock()
	latestSource, latestPhase, latestIdentity, stillEligible := watchEligibleLocked(a)
	a.mu.Unlock()
	if !stillEligible || latestSource != source || latestPhase != phase ||
		!watchSameDisplay(previous, latestIdentity) || ctx.Err() != nil {
		return
	}
	if err := a.detect(ctx, source); err != nil {
		return // next tick retries unavailable/read-only discovery
	}
	watchResumeIfArmed(ctx, a, opts)
}

func watchResumeIfArmed(ctx context.Context, a *agent, opts WatchOptions) {
	if !opts.AllowResume || ctx.Err() != nil {
		return
	}
	a.mu.Lock()
	// Global Resume explicitly authorizes continued discovery on the same
	// source, including a new meet only if its title/date match is unique.
	// Legacy saved keys remain tied to the exact saved publication.
	if !a.updating && !a.state.GlobalKeyChecking && !a.activeLocked() && !a.state.Connecting &&
		a.pendingTicket == "" && a.state.Phase == "ready" && a.state.SourceVerified && a.state.SourceReady &&
		a.saved != nil && a.saved.Resume && a.saved.valid() && a.saved.GlobalID != "" &&
		a.global != nil && a.global.ID == a.saved.GlobalID && a.saved.Source == a.state.Source {
		target := a.globalTargetLocked()
		if !a.state.Manual && target != "" && (target != a.saved.PublicationID || !identityEqual(a.saved.Identity, a.identity)) {
			// Recheck the unique match and persist the new target under the lock.
			_ = a.startLocked(target, "", true, true)
			a.mu.Unlock()
			return
		}
	}
	approved := watchCanResumeLocked(a)
	a.mu.Unlock()
	if approved && ctx.Err() == nil {
		// A second independent lock/permission check happens in resumeSaved.
		// No connection grant, other publication ID or new token is created.
		a.resumeSaved()
	}
}
