; 停车费管理系统 - Inno Setup 安装脚本
; 需要 Inno Setup 6+ (https://jrsoftware.org/isdl.php)

#define MyAppName "停车费管理系统"
#define MyAppDirName "parkman"
#ifndef MyAppVersion
#define MyAppVersion "1.8.15"
#endif
#define MyAppPublisher "Parking Management"
#define MyAppURL "http://127.0.0.1:8080"
#define MyAppExeName "parkman.exe"

#ifndef MyOutputBaseFileName
#define MyOutputBaseFileName "ParkManSetup"
#endif

[Setup]
; 安装到用户目录，无需管理员权限
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppDirName}
UsePreviousAppDir=no
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\parkman.ico
SetupIconFile=app\static\favicon.ico
WizardImageFile=app\static\wizard-image.bmp
WizardSmallImageFile=app\static\wizard-small.bmp
Compression=lzma2
SolidCompression=yes
OutputDir=installer
OutputBaseFileName={#MyOutputBaseFileName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DisableProgramGroupPage=yes
DisableDirPage=no
DisableFinishedPage=no

[Languages]
Name: "chinese"; MessagesFile: "app\language\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: checkedonce

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "app\static\favicon.ico"; DestDir: "{app}"; DestName: "parkman.ico"; Flags: ignoreversion

[InstallDelete]
; Remove the legacy Chinese-named install directory on upgrade (user data lives in %APPDATA%).
Type: filesandordirs; Name: "{localappdata}\停车费管理系统"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\parkman.ico"; WorkingDir: "{app}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"; IconFilename: "{app}\parkman.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\parkman.ico"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: postinstall nowait skipifsilent shellexec

[UninstallRun]
Filename: "taskkill"; Parameters: "/f /im {#MyAppExeName}"; Flags: runhidden

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if not RemoveDir(ExpandConstant('{app}\__pycache__')) then
      Log('No __pycache__ to clean');
  end;
end;
