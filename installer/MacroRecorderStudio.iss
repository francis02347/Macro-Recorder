#ifndef AppVersion
  #define AppVersion GetEnv("APP_VERSION")
#endif

#if AppVersion == ""
  #error "Set APP_VERSION before compiling the installer."
#endif

[Setup]
AppId={{D7097DB8-2268-4F20-9F30-40453D5A297C}
AppName=Macro Recorder Studio
AppVersion={#AppVersion}
AppPublisher=Macro Recorder Studio
DefaultDirName={localappdata}\Programs\Macro Recorder Studio
DefaultGroupName=Macro Recorder Studio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=MacroRecorderStudio-Setup-{#AppVersion}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
UninstallDisplayIcon={app}\MacroRecorderStudio.exe

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "..\dist\MacroRecorderStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Macro Recorder Studio"; Filename: "{app}\MacroRecorderStudio.exe"
Name: "{autodesktop}\Macro Recorder Studio"; Filename: "{app}\MacroRecorderStudio.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MacroRecorderStudio.exe"; Description: "Launch Macro Recorder Studio"; Flags: postinstall nowait skipifsilent
