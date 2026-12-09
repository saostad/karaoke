; Windows installer for Karaoke (Inno Setup 6). Built by CI for every release:
;   iscc /DAppVersion=0.1.42 /DBundleDir=unpacked\Karaoke /DOutputDir=dist installer\karaoke.iss
; BundleDir is the unzipped dist/Karaoke-<version>.zip (scripts/make_bundle.py).
;
; Installs per user (no admin rights) into %LOCALAPPDATA%\Programs\Karaoke with a Start menu
; shortcut. Like the zip, the installer is small: on first start the app downloads uv,
; Python and its libraries, and the AI components when the first song is processed, all
; into %USERPROFILE%\Karaoke (kept when the app is uninstalled; it holds your songs).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef BundleDir
  #define BundleDir "..\dist\Karaoke"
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
UninstallDisplayIcon={app}\karaoke.ico
UninstallDisplayName=Karaoke
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; Replace the app code on upgrade (a removed file must not linger); the downloaded Python
; environment in app\.venv is kept and updated by the starter.
Type: filesandordirs; Name: "{app}\app\karaoke"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\launchers\karaoke.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Karaoke"; Filename: "{app}\Karaoke.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\karaoke.ico"; Comment: "Start Karaoke (opens in your browser)"
Name: "{autodesktop}\Karaoke"; Filename: "{app}\Karaoke.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\karaoke.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\Karaoke.cmd"; WorkingDir: "{app}"; Description: "Start Karaoke now"; Flags: postinstall nowait skipifsilent shellexec

[UninstallDelete]
; What running the app added inside its folder: the Python environment (app\.venv) and
; Python's __pycache__ folders. Songs and settings in %USERPROFILE%\Karaoke are kept.
Type: filesandordirs; Name: "{app}\app"
