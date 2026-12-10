; Windows installer for Karaoke (Inno Setup 6). Built by CI for every release:
;   iscc /DAppVersion=0.1.42 /DBundleDir=stage /DOutputDir=dist installer\karaoke.iss
; BundleDir holds Karaoke.exe (installer\KaraokeLauncher.cs, compiled with csc.exe) and app\
; (the app's code: pyproject.toml, uv.lock, README.md, LICENSE, karaoke\).
;
; Installs per user (no admin rights) into %LOCALAPPDATA%\Programs\Karaoke with a Start menu
; shortcut. The installer is small: on first start Karaoke.exe downloads uv, Python and the
; app's libraries, and the AI components when the first song is processed, all into
; %USERPROFILE%\Karaoke, which also holds the songs and is kept when Karaoke is uninstalled
; (the uninstaller offers to delete the downloaded components in it).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef BundleDir
  #define BundleDir "..\dist\stage"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{7B1E4C2A-5D3F-4E8B-9A61-2C7F0D9E4B13}
AppName=Karaoke
AppVersion={#AppVersion}
AppVerName=Karaoke {#AppVersion}
AppPublisher=Karaoke
DefaultDirName={localappdata}\Programs\Karaoke
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=Karaoke-Setup-{#AppVersion}
SetupIconFile=..\launchers\karaoke.ico
UninstallDisplayIcon={app}\Karaoke.exe
UninstallDisplayName=Karaoke
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; Replace the app code on upgrade (a removed file must not linger). Older versions had a
; console starter and kept the Python environment inside the app folder.
Type: filesandordirs; Name: "{app}\app\karaoke"
Type: filesandordirs; Name: "{app}\app\.venv"
Type: files; Name: "{app}\Karaoke.cmd"
Type: files; Name: "{app}\karaoke.ico"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Karaoke"; Filename: "{app}\Karaoke.exe"; WorkingDir: "{app}"; Comment: "Karaoke: its icon appears next to the clock"
Name: "{autodesktop}\Karaoke"; Filename: "{app}\Karaoke.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
; "Start Karaoke when I log in" (set from Karaoke's menu): removed with the app.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Karaoke"; Flags: uninsdeletevalue dontcreatekey

[Run]
Filename: "{app}\Karaoke.exe"; WorkingDir: "{app}"; Description: "Start Karaoke now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\Karaoke.exe"; Parameters: "--quit"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "QuitKaraoke"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\app"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { an upgrade: quit the running Karaoke so the new version starts fresh }
  if FileExists(ExpandConstant('{app}\Karaoke.exe')) then
    Exec(ExpandConstant('{app}\Karaoke.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Runtime: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    Runtime := ExpandConstant('{%USERPROFILE}\Karaoke\runtime');
    if DirExists(Runtime) and (SuppressibleMsgBox(
        'Also delete the components Karaoke downloaded (Python and the AI libraries, in ' +
        Runtime + ')?' + #13#10#13#10 + 'Your songs and settings are kept.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES) then
      DelTree(Runtime, True, True, True);
  end;
end;
