#define MyAppName "Parking Manager"
#define MyAppVersion "1.1.1"
#define MyAppExeName "ParkingManager.exe"
[Setup]
AppId={{B1E2D43B-6D55-4E9D-9F70-6C7A7A0A1D11}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher="Parking Manager"
DefaultDirName={autopf}\Parking Manager
DefaultGroupName={#MyAppName}
SetupIconFile=assets\logo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
OutputDir=Output
OutputBaseFilename=ParkingManager-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64
[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "assets\logo.ico"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\logo.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\logo.ico"; Tasks: desktopicon
[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Дополнительные задачи:"; Flags: unchecked
[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Запустить Parking Manager"; Flags: nowait postinstall skipifsilent
