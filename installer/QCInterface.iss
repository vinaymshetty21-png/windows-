; Inno Setup 6 script  ->  dist\QC-Interface-Setup-<version>.exe
; Run AFTER pyinstaller (needs dist\QCInterface\).  Build with:  iscc installer\QCInterface.iss
#define AppName    "QC Interface"
#define AppVersion "1.0.0"
#define AppExe     "QCInterface.exe"

[Setup]
AppId={{B7C2E1A4-5D3F-4C8A-9E21-6A1F0D7B4C93}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppName}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=QC-Interface-Setup-{#AppVersion}
SetupIconFile=qcinterface.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"
Name: "firewall"; Description: "Allow analyzers on the lab network to connect (adds a Windows Firewall rule for private and domain networks)"

[Dirs]
; Data folder: survives updates and uninstall. All local users may read/write it.
Name: "{commonappdata}\{#AppName}"; Permissions: users-modify

[Files]
Source: "..\dist\QCInterface\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\{#AppName} (Demo)"; Filename: "{app}\{#AppExe}"; Parameters: "--demo"
Name: "{group}\Reset administrator password"; Filename: "{app}\{#AppExe}"; Parameters: "--reset-password"
Name: "{group}\Open data folder"; Filename: "{commonappdata}\{#AppName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#AppName}"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=private,domain"; Flags: runhidden; Tasks: firewall
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName} now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#AppName}"""; Flags: runhidden; RunOnceId: "DelFirewallRule"
