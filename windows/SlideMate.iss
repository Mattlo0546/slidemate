; SlideMate for Windows: the installer (Inno Setup 6). Built by scripts/build-windows.ps1, which fills build\windows\
; with the bundled Python, the server and the launcher, then runs:  iscc /DAppVersion=x.y.z windows\SlideMate.iss
;
; Installs for the current user only (no administrator password), into %LOCALAPPDATA%\Programs\SlideMate. Your
; settings, chats and lecture notes live in %APPDATA%\SlideMate and are kept when SlideMate is updated or removed.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define Src "..\build\windows"

[Setup]
AppId={{6A0F4C2E-5D7B-4B8E-9C1A-51DE3A7E0B21}
AppName=SlideMate
AppVersion={#AppVersion}
AppVerName=SlideMate {#AppVersion}
AppPublisher=SlideMate
AppPublisherURL=https://github.com/Mattlo0546/slidemate
AppSupportURL=https://github.com/Mattlo0546/slidemate/issues
DefaultDirName={localappdata}\Programs\SlideMate
DefaultGroupName=SlideMate
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=SlideMate-{#AppVersion}-Windows-Setup
SetupIconFile=SlideMate.ico
UninstallDisplayIcon={app}\SlideMate.ico
UninstallDisplayName=SlideMate
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ChangesAssociations=yes

[Tasks]
Name: "desktopicon"; Description: "Put a SlideMate icon on the desktop"; Flags: unchecked

[InstallDelete]
; An update replaces the app (never your data, which is in %APPDATA%\SlideMate).
Type: filesandordirs; Name: "{app}\server"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#Src}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\SlideMate"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\SlideMate.ico"; Comment: "Study your slides with an AI tutor"
Name: "{userdesktop}\SlideMate"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\SlideMate.ico"; Tasks: desktopicon

[Registry]
; "Open with → SlideMate" for PDFs (SlideMate doesn't take over as the default PDF app).
Root: HKCU; Subkey: "Software\Classes\SlideMate.PDF"; ValueType: string; ValueData: "PDF (SlideMate)"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\SlideMate.PDF\DefaultIcon"; ValueType: string; ValueData: "{app}\SlideMate.ico"
Root: HKCU; Subkey: "Software\Classes\SlideMate.PDF\shell\open\command"; ValueType: string; ValueData: """{app}\python\pythonw.exe"" ""{app}\launcher.pyw"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\.pdf\OpenWithProgids"; ValueType: none; ValueName: "SlideMate.PDF"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; Description: "Open SlideMate"; Flags: nowait postinstall skipifsilent
; An update from inside SlideMate runs silently: open it again afterwards (not with /NOLAUNCH, used by tests).
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; Flags: nowait; Check: RelaunchAfterUpdate

[UninstallRun]
; Close SlideMate first (its server and windows), so its files can be removed.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -like '{app}\*' -or $_.CommandLine -like '*\SlideMate\browser*' } | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"""; Flags: runhidden waituntilterminated; RunOnceId: "StopSlideMate"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function RelaunchAfterUpdate(): Boolean;
var
  i: Integer;
begin
  Result := WizardSilent;
  for i := 1 to ParamCount do
    if CompareText(ParamStr(i), '/NOLAUNCH') = 0 then
      Result := False;
end;
