; SwimTab Sync — Inno Setup 6, current-user-only installer.
; Build (no installation/registry writes during compilation):
; ISCC.exe /DAppVersion=0.3.1 /DSourceExe="C:\build\SwimTab-Sync.exe" /DOutputDir="C:\artifacts" SwimTab-Sync.iss
; Result: SwimTab-Sync-Setup-0.3.1.exe.
;
; Updating or uninstalling a running agent NEVER force-kills it. With clear
; consent, the bundled EXE's --installer-stop performs a graceful local exit.
; Silent updates/uninstalls while an agent is running require /ALLOWSTOPAGENT.
; The DPAPI pairing under {localappdata}\SwimTab\LiveInfo is not installed,
; migrated, deleted or modified by this script.

#ifndef AppVersion
  #error Pass AppVersion via installer/build.ps1
#endif
#ifndef SourceExe
  #define SourceExe "..\SwimTab-Sync.exe"
#endif
#ifndef OutputDir
  #define OutputDir ".\output"
#endif

#define AppName "SwimTab Sync"
#define AppExe "SwimTab-Sync.exe"
#define MaintExe "SwimTab-Sync-InstallHelper.exe"

[Setup]
AppId={{B9BEB9A6-3344-4B5E-9E2B-9B9A7F2D64C1}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=SwimTab
DefaultDirName={localappdata}\Programs\SwimTab Sync
DefaultGroupName=SwimTab Sync
UsePreviousAppDir=no
UsePreviousTasks=no
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
WizardStyle=modern
MinVersion=10.0
ArchitecturesAllowed=x64os
OutputDir={#OutputDir}
OutputBaseFilename=SwimTab-Sync-Setup-{#AppVersion}
SetupIconFile=..\winres\sync.ico
VersionInfoVersion={#AppVersion}.0
VersionInfoProductVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} {#AppVersion} Setup
VersionInfoCompany=SwimTab
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
Uninstallable=yes
CreateUninstallRegKey=yes
UninstallDisplayName=SwimTab Sync
UninstallDisplayIcon={app}\SwimTab-Sync.exe
SetupLogging=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "autostart"; Description: "Запускать SwimTab Sync при входе в Windows"; GroupDescription: "Дополнительно:"
Name: "desktopicon"; Description: "Создать значок на рабочем столе"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Files]
; A separate dontcopy helper is necessary: PrepareToInstall runs BEFORE
; normal extraction, so we cannot invoke the installed binary at that point.
; Inno unpacks this temporary copy only when a running agent needs stopping.
Source: "{#SourceExe}"; DestDir: "{tmp}"; DestName: "{#MaintExe}"; Flags: dontcopy noencryption
Source: "{#SourceExe}"; DestDir: "{app}"; DestName: "{#AppExe}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\SwimTab Sync"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{userdesktop}\SwimTab Sync"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; Optional user-selected launch on the Finish page, OFF by default.
Filename: "{app}\{#AppExe}"; Description: "Открыть SwimTab Sync"; Flags: postinstall nowait skipifsilent unchecked

; There is intentionally no [UninstallDelete] section: Setup never removes
; DPAPI pairing; Inno owns only its installed EXE/shortcuts/uninstall entry.

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  RunValueName = 'SwimTabLiveInfo';
  RunSuffix = '" --no-open';

var
  StartupDefault: Boolean;

function InstallExePath(): String;
begin
  Result := ExpandConstant('{app}\{#AppExe}');
end;

function InstalledStartupCommand(): String;
begin
  Result := '"' + InstallExePath() + '" --no-open';
end;

function IsKnownSwimTabStartup(const Value: String): Boolean;
var
  ExePath: String;
begin
  Result := False;
  if (Length(Value) <= Length(RunSuffix) + 2) or (Copy(Value, 1, 1) <> '"') then
    Exit;
  if CompareText(Copy(Value, Length(Value) - Length(RunSuffix) + 1, Length(RunSuffix)), RunSuffix) <> 0 then
    Exit;
  ExePath := Copy(Value, 2, Length(Value) - Length(RunSuffix) - 1);
  Result := CompareText(ExtractFileName(ExePath), '{#AppExe}') = 0;
end;

function CurrentRunCommand(var Value: String): Boolean;
begin
  Result := RegQueryStringValue(HKCU, RunKey, RunValueName, Value);
end;

function DetectStartupDefault(): Boolean;
var
  Existing: String;
begin
  if CurrentRunCommand(Existing) then
  begin
    // Existing portable/installed startup enabled => keep checked.
    // An unexpected foreign value must not be overwritten or deleted.
    Result := IsKnownSwimTabStartup(Existing);
    Exit;
  end;
  // A previous Inno install OR portable pairing with no Run value means the
  // user intentionally left autostart off. Fresh first install defaults on.
  Result := (GetPreviousData('InstalledBySwimTabSetup', '') <> '1') and
    (not FileExists(ExpandConstant('{localappdata}\SwimTab\LiveInfo\pairing.bin'))) and
    (not FileExists(AddBackslash(WizardDirValue()) + '{#AppExe}'));
end;

function HasExplicitTaskList(): Boolean;
var
  I: Integer;
  Arg: String;
begin
  Result := False;
  for I := 1 to ParamCount() do
  begin
    Arg := UpperCase(ParamStr(I));
    if (Pos('/TASKS=', Arg) = 1) or (Pos('/MERGETASKS=', Arg) = 1) then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

procedure InitializeWizard();
begin
  StartupDefault := DetectStartupDefault();
  // Select task by NAME, never list index: GroupDescription adds UI rows.
  // An explicit /TASKS= or /MERGETASKS= is always authoritative.
  if not HasExplicitTaskList() then
  begin
    if StartupDefault then
      WizardSelectTasks('autostart')
    else
      WizardSelectTasks('!autostart');
  end;
end;

function WantsStartup(): Boolean;
var
  Existing: String;
begin
  if WizardSilent() then
  begin
    // Silent setup never creates NEW startup authorization by default.
    // Existing portable/installed Run choice stays enabled. A caller can
    // explicitly request /TASKS=autostart or /TASKS=desktopicon instead.
    if HasExplicitTaskList() then
      Result := WizardIsTaskSelected('autostart')
    else
      Result := CurrentRunCommand(Existing) and IsKnownSwimTabStartup(Existing);
    Exit;
  end;
  Result := WizardIsTaskSelected('autostart');
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'InstalledBySwimTabSetup', '1');
end;

function HasExplicitStopConsent(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount() do
    if CompareText(ParamStr(I), '/ALLOWSTOPAGENT') = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

// Used solely by an explicitly approved in-app upgrade. Ordinary installs,
// upgrades and uninstalls never start the agent automatically.
function HasExplicitRestartAgent(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount() do
    if CompareText(ParamStr(I), '/RESTARTAGENT') = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

// Go's --installer-check performs local authenticated health verification
// WITHOUT exposing an HTTP client to WinHTTP proxy or redirect settings.
// Exit status: 0 = port absent, 2 = verified own agent, 1 = unknown or error.
// The helper must never send a publication or change stored DPAPI pairing.
function LocalAgentStatus(const ExePath: String): Integer;
var
  Code: Integer;
begin
  Result := 1;
  if not Exec(ExePath, '--installer-check', '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Exit;
  if (Code = 0) or (Code = 1) or (Code = 2) then
    Result := Code;
end;

function AskToStopRunningAgent(const IsUninstall: Boolean): Boolean;
var
  Purpose: String;
begin
  if HasExplicitStopConsent() then
  begin
    Result := True;
    Exit;
  end;
  if (not IsUninstall and WizardSilent()) or (IsUninstall and UninstallSilent()) then
  begin
    Result := False; // No silent forced shutdown; /ALLOWSTOPAGENT is opt-in.
    Exit;
  end;
  if IsUninstall then
    Purpose := 'удалением'
  else
    Purpose := 'установкой или обновлением';
  Result := MsgBox('SwimTab Sync сейчас работает. Перед ' + Purpose +
    ' требуется штатно завершить синхронизацию. Сохранённое подключение останется на компьютере.' + #13#10 + #13#10 +
    'Разрешить безопасное завершение SwimTab Sync?', mbConfirmation, MB_YESNO) = IDYES;
end;

function RunStopHelper(const ExePath: String): Boolean;
var
  Code: Integer;
begin
  // The helper itself checks local agent ownership and returns zero ONLY when
  // no instance remains or graceful shutdown is confirmed. Never process-kill.
  Result := Exec(ExePath, '--installer-stop', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  if Result then
    Result := LocalAgentStatus(ExePath) = 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  OldStartup: String;
  AgentStatus: Integer;
begin
  Result := '';
  // Protect foreign applications even if they reuse the HKCU Run value name.
  if WantsStartup() and CurrentRunCommand(OldStartup) and
    (not IsKnownSwimTabStartup(OldStartup)) then
  begin
    Result := 'Невозможно включить автозапуск: значение Windows уже принадлежит другой программе. Уберите конфликт вручную и повторите установку.';
    Exit;
  end;
  try
    ExtractTemporaryFile('{#MaintExe}');
  except
    Result := 'Не удалось подготовить безопасную проверку и завершение SwimTab Sync. Установка отменена.';
    Exit;
  end;
  AgentStatus := LocalAgentStatus(ExpandConstant('{tmp}\{#MaintExe}'));
  if AgentStatus = 1 then
  begin
    Result := 'Локальный порт 18765 занят неизвестной программой. Установка остановлена, завершите конфликтующее приложение вручную.';
    Exit;
  end;
  if AgentStatus = 0 then
    Exit;
  if not AskToStopRunningAgent(False) then
  begin
    Result := 'SwimTab Sync работает. Установка отменена до получения согласия на штатное завершение. Для автоматизированной установки используйте /ALLOWSTOPAGENT только после явного разрешения.';
    Exit;
  end;
  if not RunStopHelper(ExpandConstant('{tmp}\{#MaintExe}')) then
    Result := 'SwimTab Sync не удалось штатно завершить. Сначала завершите приложение через панель и повторите установку.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  OldStartup: String;
  LaunchCode: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  if WantsStartup() then
  begin
    if CurrentRunCommand(OldStartup) and (not IsKnownSwimTabStartup(OldStartup)) then
    begin
      MsgBox('Не удалось настроить автозапуск из-за конфликтующей записи Windows.', mbError, MB_OK);
      Exit;
    end;
    if not RegWriteStringValue(HKCU, RunKey, RunValueName, InstalledStartupCommand()) then
      MsgBox('SwimTab Sync установлен, но автозапуск не удалось включить. Его можно включить позже в настройках.', mbError, MB_OK);
  end
  else if CurrentRunCommand(OldStartup) and IsKnownSwimTabStartup(OldStartup) then
    RegDeleteValue(HKCU, RunKey, RunValueName);

  // Only an updater-confirmed silent upgrade requests background relaunch.
  // This happens after successful extraction to {app}; existing --no-open
  // means no browser popup, no new startup registry entry and no broad
  // authorization of a different publication.
  if WizardSilent() and HasExplicitRestartAgent() then
    if not Exec(InstallExePath(), '--no-open', '', SW_HIDE, ewNoWait, LaunchCode) then
      Log('SwimTab Sync was updated but could not be restarted automatically.');
end;

function InitializeUninstall(): Boolean;
var
  AgentStatus: Integer;
begin
  Result := False;
  AgentStatus := LocalAgentStatus(InstallExePath());
  if AgentStatus = 1 then
  begin
    if not UninstallSilent() then
      MsgBox('Локальный порт 18765 занят неизвестной программой. Удаление остановлено.', mbError, MB_OK);
    Exit;
  end;
  if (AgentStatus = 2) and (not AskToStopRunningAgent(True)) then
  begin
    if not UninstallSilent() then
      MsgBox('Удаление отменено: для работающего SwimTab Sync необходимо согласие на штатное завершение.', mbInformation, MB_OK);
    Exit;
  end;
  if (AgentStatus = 2) and (not RunStopHelper(InstallExePath())) then
  begin
    if not UninstallSilent() then
      MsgBox('Не удалось штатно завершить SwimTab Sync. Закройте приложение и повторите удаление.', mbError, MB_OK);
    Exit;
  end;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Existing: String;
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  // Remove ONLY a startup entry pointing at this installed EXE. An older
  // portable EXE in Downloads or a user-modified value must survive uninstall.
  if CurrentRunCommand(Existing) and
    (CompareText(Existing, InstalledStartupCommand()) = 0) then
    RegDeleteValue(HKCU, RunKey, RunValueName);
end;
