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
OutputDir=..\..\dist\installer
OutputBaseFilename=dj-digger-{#AppVersion}-windows-x64-test
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\dj-digger-gui.exe
; Tells Explorer to refresh its icon cache, so an upgrade with a new app icon updates existing shortcuts.
ChangesAssociations=yes
[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"
[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
[Files]
Source: "..\..\dist\dj-digger\*"; DestDir: "{app}"; Excludes: "\dj-digger-host.exe"; Flags: ignoreversion recursesubdirs createallsubdirs
; Last: until it exists the browser cannot start a host that would lock the libraries being replaced.
Source: "..\..\dist\dj-digger\dj-digger-host.exe"; DestDir: "{app}"; Flags: ignoreversion
[InstallDelete]
Type: files; Name: "{app}\dj-digger-host.exe.*.old"
[UninstallDelete]
Type: files; Name: "{app}\dj-digger-host.exe.*.old"
[Icons]
Name: "{group}\dj-digger"; Filename: "{app}\dj-digger-gui.exe"
Name: "{autodesktop}\dj-digger"; Filename: "{app}\dj-digger-gui.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\dj-digger-gui.exe"; Description: "{cm:LaunchProgram,dj-digger}"; Flags: postinstall nowait skipifsilent

[Code]
// The browser keeps the extension host running and restarts it about a second after it exits, and the
// host locks its executable and the shared libraries. Moving the running file aside (allowed on Windows)
// stops the restart; then the hosts are ended. The extension reconnects once the new host is copied.
procedure StopBrowserHost;
var
  Host: String;
  ResultCode: Integer;
begin
  Host := ExpandConstant('{app}\dj-digger-host.exe');
  if FileExists(Host) then
    RenameFile(Host, Host + '.' + GetDateTimeString('yyyymmddhhnnss', '-', ':') + '.old');
  // Per-user: ends only this user's hosts; another installation's host simply reconnects.
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM dj-digger-host.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Analysis helpers outlive nothing legitimate here: a running desktop holds AppMutex and stops setup earlier.
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM dj-digger-analysis.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(1000);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    StopBrowserHost;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopBrowserHost;
end;
