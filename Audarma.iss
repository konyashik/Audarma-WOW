; Inno Setup — инсталлер Audarma (переводчик чата WoW)
; Сборка: ISCC.exe Audarma.iss  -> Output\AudarmaSetup.exe

#define AppName "Audarma"
#define AppVersion "1.0.0"
#define AppExe "Audarma.exe"

[Setup]
AppId={{A0DA9A00-5432-4A11-9C0E-AVDARMA00WOW}}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=konyashik
AppSupportURL=https://github.com/konyashik/Audarma-WOW
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=AudarmaSetup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile=app_icon.ico

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Ярлыки:"
Name: "autostart"; Description: "Запускать при входе в Windows"; GroupDescription: "Автозапуск:"; Flags: unchecked

[Files]
Source: "dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\README.txt"; DestDir: "{app}"; Flags: ignoreversion isreadme
; папка аддона рядом с exe — приложение установит её в WoW через мастер
Source: "dist\Audarma\*"; DestDir: "{app}\Audarma"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Удалить {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; \
    ValueType: string; ValueName: "Audarma"; ValueData: """{app}\{#AppExe}"""; \
    Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExe}"; Description: "Запустить {#AppName}"; \
    Flags: nowait postinstall skipifsilent
