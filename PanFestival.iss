; PanFestival Setup — Inno Setup script
; Branded to match the app: PF icon, key-art purples, Panhead Industries.
; Build: run the PyInstaller one-liner first (dist\PanFestival.exe),
; then compile this script with Inno Setup 6 (ISCC.exe).

#define MyAppName "PanFestival"
#define MyAppVersion "1.0.2"
#define MyAppPublisher "Panhead Industries"
#define MyAppURL "https://github.com/panhead2016/PanFestival"
#define MyAppExeName "PanFestival.exe"

[Setup]
AppId={{5505B15E-ED22-412C-8FD6-68B58FF0808E}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={pf32}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=PanFestival-Setup
SetupIconFile=panfestival.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
WizardStyle=modern
WizardImageFile=installer\wizard-large.bmp
WizardSmallImageFile=installer\wizard-small.bmp
Compression=lzma2/max
SolidCompression=yes
PrivilegesRequired=admin
MinVersion=10.0
CloseApplications=yes
VersionInfoVersion=1.0.2.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=PanFestival Setup
VersionInfoProductName={#MyAppName}
VersionInfoCopyright=Panhead Industries

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Dirs]
; blurlconvert writes its master_audio.mp4 next to itself while it
; works, so the tools folder must stay writable after an admin
; install. Only this subfolder gets the grant — the app itself and
; everything else in {app} stays locked down as usual.
Name: "{app}\tools"; Permissions: users-modify

[Files]
Source: "dist\PanFestival.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "blurlconvert.exe"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "ffmpeg.exe"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "keys.bin"; DestDir: "{app}\tools"; Flags: ignoreversion

[Icons]
Name: "{group}\PanFestival"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall PanFestival"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PanFestival"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch PanFestival"; Flags: nowait postinstall skipifsilent
