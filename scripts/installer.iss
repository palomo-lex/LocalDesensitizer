; Inno Setup 6 installer script for LocalDesensitizer
; Install Inno Setup 6 and run: iscc scripts\installer.iss

#define MyAppName "本地合规脱敏工具"
#define MyAppVersion "0.1.0"
#define MyAppExeName "LocalDesensitizer.exe"

[Setup]
AppId={{8F9C3A21-7D4E-4B12-9A55-202612260001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\LocalDesensitizer
DefaultGroupName={#MyAppName}
OutputDir=..\dist
OutputBaseFilename=LocalDesensitizer-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
PrivilegesRequired=lowest

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\LocalDesensitizer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
