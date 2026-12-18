#ifndef AppVersion
  #error AppVersion must be supplied by packaging/windows/build.py
#endif
[Setup]
AppId={{0A2D7B4C-42B7-4C68-8A94-7032A35116D3}
AppName=dj-digger
AppVersion={#AppVersion}
AppPublisher=Filip Białogrecki
DefaultDirName={localappdata}\Programs\dj-digger
DefaultGroupName=dj-digger
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 1809 (build 17763) is the oldest Windows Qt 6.11 and 6.12 support; Qt 6.13 drops Windows 10.
MinVersion=10.0.17763
CloseApplications=no
RestartApplications=no
AppMutex=dj-digger-desktop-install
SetupMutex=dj-digger-setup
ShowLanguageDialog=no
UsePreviousLanguage=yes
UsePreviousAppDir=yes
UsePreviousTasks=yes
OutputDir=..\..\dist\installer
OutputBaseFilename=dj-digger-{#AppVersion}-windows-x64-test
Compression=lzma2/normal
LZMANumBlockThreads=2
SolidCompression=yes
; DJ Digger is dark only: the background is the app's; the record and the icon are wizard\*.png
; (packaging/windows/wizard_images.py), one per DPI image area Setup picks from.
WizardStyle=modern dark hidebevels
WizardBackColor=#0b0b0e
WizardImageFile=wizard\record-*.png
WizardImageBackColor=#0b0b0e
WizardSmallImageFile=wizard\icon-*.png
WizardSmallImageBackColor=#0b0b0e
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\dj-digger-gui.exe
; Tells Explorer to refresh its icon cache, so an upgrade with a new app icon updates existing shortcuts.
ChangesAssociations=yes
[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"
[CustomMessages]
HostNotStopped=The dj-digger browser-extension host in this folder could not be moved aside or stopped. Close the browser and try again.
#include "installer-messages.iss"
[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
[Files]
Source: "..\..\dist\dj-digger\*"; DestDir: "{app}"; Excludes: "\dj-digger-host.exe"; Flags: ignoreversion recursesubdirs createallsubdirs
; Last: until it exists the browser cannot start a host that would lock the libraries being replaced.
Source: "..\..\dist\dj-digger\dj-digger-host.exe"; DestDir: "{app}"; Flags: ignoreversion; AfterInstall: FilesCopied
[UninstallDelete]
Type: files; Name: "{app}\dj-digger-host.exe.*.old"
[Icons]
Name: "{group}\dj-digger"; Filename: "{app}\dj-digger-gui.exe"; BeforeInstall: StartShortcuts
Name: "{autodesktop}\dj-digger"; Filename: "{app}\dj-digger-gui.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\dj-digger-gui.exe"; Description: "{cm:LaunchProgram,dj-digger}"; Flags: postinstall nowait skipifsilent; Check: LaunchDesktop; BeforeInstall: LogLaunch

[Code]
// The browser keeps the extension host running and restarts it about a second after it exits, and the
// host locks its executable and the shared libraries. Moving the running file aside (allowed on Windows)
// stops the restart; then this folder's hosts are ended. The extension reconnects once the new host is
// copied. The parked copy is deleted only after a successful install and put back after a failed one.
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{0A2D7B4C-42B7-4C68-8A94-7032A35116D3}_is1';
var
  HostPath, ParkedHost: String;
  Installed, IsUpgrade, FromDesktop, Copying: Boolean;
  PreviousDir: String;
  LastPercent: Integer;

<event('InitializeSetup')>
function DetectUpgrade: Boolean;
var
  DataHome: String;
begin
  IsUpgrade := RegQueryStringValue(HKCU64, UninstallKey, 'Inno Setup: App Path', PreviousDir)
    and (PreviousDir <> '') and FileExists(AddBackslash(PreviousDir) + 'dj-digger-gui.exe');
  FromDesktop := ExpandConstant('{param:DJDUPDATE|0}') = '1';
  // The previous desktop passed only its private setup.log path to the installer.
  if IsUpgrade and not FromDesktop then
  begin
    DataHome := GetEnv('XDG_DATA_HOME');
    if DataHome = '' then
      DataHome := GetEnv('USERPROFILE') + '\.local\share';
    FromDesktop := CompareText(ExpandConstant('{param:LOG|}'),
      AddBackslash(DataHome) + 'dj-digger\updates\setup.log') = 0;
  end;
  Result := not FromDesktop or IsUpgrade;
end;

#include "installer-ui.iss"

procedure Report(Stage: String; Percent: Integer);
begin
  Log(Format('DJD stage=%s progress=%d', [Stage, Percent]));
  if not WizardSilent then
    InstallerProgress(Stage, Percent);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := IsUpgrade and (PageID <> wpPreparing) and (PageID <> wpInstalling);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  // Inno forces wpReady if all earlier pages were skipped and rejects synchronous
  // Next until the wizard is visible. Queue BM_CLICK for the first message loop.
  if IsUpgrade and not WizardSilent and (CurPageID = wpReady) then
    PostMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);
end;

function LaunchDesktop: Boolean;
begin
  Result := Installed and (not IsUpgrade or FromDesktop);
end;

procedure LogLaunch;
begin
  Log('DJD launching desktop');
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
var
  Percent: Integer;
begin
  if Copying and (MaxProgress > 0) then
  begin
    Percent := Trunc(100.0 * CurProgress / MaxProgress);
    if (Percent < 100) and (Percent <> LastPercent) then
    begin
      LastPercent := Percent;
      Report('copy', Percent);
    end;
  end;
end;

procedure FilesCopied;
begin
  Copying := False;
  Report('copy', 100);
end;

procedure StartShortcuts;
begin
  Report('shortcuts', -1);
end;

function ParkHost: Boolean;
begin
  Result := True;
  HostPath := ExpandConstant('{app}\dj-digger-host.exe');
  if FileExists(HostPath) then
  begin
    ParkedHost := HostPath + '.' + GetDateTimeString('yyyymmddhhnnss', '-', ':') + '.old';
    Result := RenameFile(HostPath, ParkedHost);
    if not Result then
    begin
      Log('Could not move the running extension host aside.');
      ParkedHost := '';
    end;
  end;
end;

procedure RestoreHost;
begin
  if ParkedHost <> '' then
    if not FileExists(HostPath) then
      if RenameFile(ParkedHost, HostPath) then
      begin
        Log('DJD restored host');
        ParkedHost := '';
      end
      else
        Log('DJD failed to restore parked host');
end;

// Ends the host and analysis helpers started from this folder only: a same-named process of another
// installation keeps running. None running is success; any of them still alive afterwards is failure.
// shortcut: paths compare as text (case-insensitive), so a process started through an 8.3 alias of this
// folder is not matched; its locked libraries then fail [Files], which rolls back and restores the host.
function StopFolderProcesses: Boolean;
var
  Dir, Script: String;
  ResultCode: Integer;
begin
  Dir := ExpandConstant('{app}');
  StringChangeEx(Dir, '''', '''''', True);
  Script := '$ErrorActionPreference = ''Stop''; $d = ''' + Dir + ''';' +
    ' $p = @(Get-CimInstance Win32_Process | Where-Object { (@(''dj-digger-host.exe'', ''dj-digger-analysis.exe'') -contains $_.Name)' +
    ' -and $_.ExecutablePath -and ((Split-Path -Parent $_.ExecutablePath) -eq $d) });' +
    ' foreach ($x in $p) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue };' +
    ' foreach ($x in $p) { Wait-Process -Id $x.ProcessId -Timeout 10 -ErrorAction SilentlyContinue };' +
    ' if ($p | Where-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }) { exit 1 }; exit 0';
  Result := Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -Command "' + Script + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if Result then
    Result := ResultCode = 0;
  if not Result then
    Log(Format('Could not stop the installation folder processes (code %d).', [ResultCode]));
end;

function StopBrowserHost: Boolean;
begin
  Result := True;
  if not DirExists(ExpandConstant('{app}')) then
    exit;  // A clean install: nothing of ours can be running there.
  Result := ParkHost;
  if Result then
    Result := StopFolderProcesses;
  if not Result then
    RestoreHost;
end;

// Runs before any file is changed; a non-empty result stops Setup with that message.
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  Report('prepare', -1);
  if IsUpgrade and (CompareText(PreviousDir, ExpandConstant('{app}')) <> 0) then
  begin
    Result := SetupMessage(msgInvalidDirName);
    Exit;
  end;
  Report('prepare', 100);
  Report('host', -1);
  if not StopBrowserHost then
    Result := CustomMessage('HostNotStopped')
  else
    Report('host', 100);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Root: String;
  Metadata: TFindRec;
begin
  if CurStep = ssInstall then
  begin
    Copying := True;
    LastPercent := -1;
    Report('copy', -1);
  end;
  if (CurStep = ssPostInstall) and FileExists(ExpandConstant('{app}\dj-digger-host.exe')) then
  begin
    Report('shortcuts', 100);
    Report('finish', -1);
    Installed := True;
    DelTree(ExpandConstant('{app}\dj-digger-host.exe.*.old'), False, True, False);
    ParkedHost := '';
    // Keep the installed version readable if a locked file aborts an upgrade.
    Root := ExpandConstant('{app}\_internal\');
    if FindFirst(Root + 'dj_sc_digger-*.dist-info', Metadata) then
    try
      repeat
        if (Metadata.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and
           (CompareText(Metadata.Name, 'dj_sc_digger-{#AppVersion}.dist-info') <> 0) then
          DelTree(Root + Metadata.Name, True, True, True);
      until not FindNext(Metadata);
    finally
      FindClose(Metadata);
    end;
    Report('finish', 100);
  end;
end;

// Always called; after a cancelled or failed install the previous host gets its name back.
procedure DeinitializeSetup;
begin
  if not Installed then
    RestoreHost;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    if not StopBrowserHost then
    begin
      SuppressibleMsgBox(CustomMessage('HostNotStopped'), mbError, MB_OK, IDOK);
      Abort;
    end;
end;
