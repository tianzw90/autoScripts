#define MyAppName "牛马工作台"
#define MyAppVersion "0.9.0"
#define MyAppExeName "NiuMaWorkbench.exe"

[Setup]
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
DefaultDirName={code:GetDefaultInstallDir}
DefaultGroupName={#MyAppName}
SetupIconFile=niuma\ui\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
AllowNoIcons=yes
DisableProgramGroupPage=yes
OutputDir=installer_output
OutputBaseFilename=牛马工作台_安装程序_v{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: unchecked

[Files]
Source: "dist\NiuMaWorkbench\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "logs\*"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; IconIndex: 0
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; IconIndex: 0; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动牛马工作台"; Flags: nowait postinstall skipifsilent

[Code]
function GetDefaultInstallDir(Param: string): string;
begin
  { 本机开发环境：默认装到项目目录下的 app 子目录；其他机器回退到 LocalAppData }
  if DirExists('D:\WorkProject\GitHub\autoScripts\niuma_workbench') then
    Result := 'D:\WorkProject\GitHub\autoScripts\niuma_workbench\app'
  else
    Result := ExpandConstant('{localappdata}\Programs\NiuMaWorkbench');
end;
