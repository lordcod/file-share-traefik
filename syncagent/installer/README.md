# SwimTab Sync installer (Windows, per-user)

The source of the Windows installer is [`SwimTab-Sync.iss`](SwimTab-Sync.iss). **Version 0.3.0** is the default parameter (for automatic updates from 0.2.5); the fixed `AppId` is `{B9BEB9A6-3344-4B5E-9E2B-9B9A7F2D64C1}`. Keep the AppId unchanged across future versions or Windows will create a second Installed Apps entry.

## Build — isolated Windows CI, not a production workstation

Install Inno Setup 6 on a disposable Windows runner. Build the Windows x64 Go binary from `syncagent/` with `CGO_ENABLED=0`, `GOOS=windows`, `GOARCH=amd64`, and `go build -trimpath -ldflags '-s -w -H windowsgui' -o SwimTab-Sync.exe .`. The versioned installer builds from that exact EXE; don't bundle an old portable build without `--installer-check` and `--installer-stop` support.

```powershell
& 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe' `
  '/DAppVersion=0.3.0' `
  '/DSourceExe=C:\build\syncagent\SwimTab-Sync.exe' `
  '/DOutputDir=C:\artifacts' `
  'syncagent\installer\SwimTab-Sync.iss'
```

Or run `syncagent/installer/build.ps1 -Version 0.3.0 -SourceExe C:\build\syncagent\SwimTab-Sync.exe -OutputDir C:\artifacts`. The output is **`SwimTab-Sync-Setup.exe`**, a stable filename. Compilation does not install, write the registry, close applications, create autostart, or change any competition. The embedded Go `agentVersion` must match Inno `AppVersion`. The local development machine did not have ISCC.exe; validation must include an actual compilation in CI before distribution.

Run the source-only checks with `python syncagent/installer/test_installer.py`; they do not execute installer code or access the registry. The source-only tests do **not** substitute for ISCC compilation and clean-VM installation/uninstallation tests.

## Installation and maintenance behavior

The installer uses `PrivilegesRequired=lowest`, no UAC elevation, and only the current Windows user. It installs to `%LOCALAPPDATA%\Programs\SwimTab Sync\SwimTab-Sync.exe`, adds a Start Menu shortcut, optionally a desktop shortcut, and registers the application in **Windows Settings → Installed apps** with an ordinary uninstaller. Russian is the installer language.

The first interactive install has the **Start with Windows** task selected. Existing settings take precedence: an HKCU Run value named `SwimTabLiveInfo` pointing to an existing portable or installed SwimTab Sync command (`"...\SwimTab-Sync.exe" --no-open`) stays enabled and is migrated to the installed EXE; an existing portable DPAPI pairing without that Run value (or a previous Inno install without Run) stays disabled. User can change the checkbox explicitly. Unexpected values at that registry name are never overwritten or deleted. `desktopicon` is optional and unchecked.

**Silent installs do not launch the app** and do not enable new autostart by default. They preserve an already-enabled authorized Run entry. To opt in explicitly to startup during silent install, pass `/TASKS=autostart`; to opt out use `/TASKS=desktopicon` or `/TASKS=`. The Finish-page **Open SwimTab Sync** checkbox is unchecked and suppressed for `/SILENT` and `/VERYSILENT`.

For **in-app updates only**, an already confirmed and verified updater may pass `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLOWSTOPAGENT /RESTARTAGENT` while the agent is idle. After successful file replacement, `/RESTARTAGENT` launches the installed executable once with `--no-open` (no browser or new autostart grant). Ordinary silent/interactive installations without `/RESTARTAGENT` never perform this automatic restart.

On install or upgrade, the bundled helper is extracted to Inno's temporary directory and invoked as `--installer-check` **before replacing the existing EXE**. Helper exit code **0** means the port is free; **2** means a verified SwimTab agent is running; **1 or unexpected** means blocked/unknown and aborts setup. For an active agent, the interactive installer first requests consent; only then calls `--installer-stop` and confirms `--installer-check` returns 0. No forced process termination, no Restart Manager kill, no window-close broadcast, no token logging. A running-agent silent install aborts without an explicit `/ALLOWSTOPAGENT` opt-in. The same guard and consent apply before uninstall, using the installed EXE.

The encrypted per-user DPAPI pairing `%LOCALAPPDATA%\SwimTab\LiveInfo\pairing.bin` is deliberately **outside `{app}`**. The installer does not read, edit, migrate, or delete it on update or uninstall. On uninstall only the `SwimTabLiveInfo` Run value **exactly pointing to this installed EXE** is removed; a portable or user-modified startup entry is untouched. No arbitrary directory cleanup and no custom URL protocol registration/removal are performed.

## Disposable Windows VM test matrix (never the live timing workstation)

1. Fresh install as non-admin: location, menu link, Installed Apps entry and uninstall verified. New interactive startup checkbox selected; desktop checkbox unchecked; optional Finish launch unchecked.
2. Fresh `/VERYSILENT` install: no app launch and no new HKCU Run value unless `/TASKS=autostart` was specified.
3. Portable upgrade with `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\SwimTabLiveInfo` enabled: startup remains enabled and points to installed EXE with `--no-open`. Without existing Run but with portable DPAPI pairing, task remains unchecked by default. Verify pairing bytes unchanged.
4. Repeat upgrade after manually disabling startup: remains disabled. No duplicate Installed Apps entries.
5. Active agent with consent: `--installer-check` gives 2, installer requests consent, `--installer-stop` exits 0 and health port frees before EXE replacement. Decline consent: install aborts with old EXE intact. Simulate unknown/foreign port: installer fails closed without killing it.
6. Active agent with `/VERYSILENT`: install/uninstall aborts without `/ALLOWSTOPAGENT`. With explicit opt-in, graceful stop succeeds. No new or old publication is sent by the maintenance helper.
7. Uninstall: EXE, shortcuts, installed-app entry removed; pairing file bytes preserved; only the Run value matching installed EXE is deleted. Other Run entries, portable-run command, custom URL protocol and user files remain untouched.

The installer intentionally does **not** provide blanket device authorization. An unpaired/new publication still requires its own SwimTab Panel connection ticket and explicit user approval; installation/startup alone cannot transfer any saved per-publication token.
