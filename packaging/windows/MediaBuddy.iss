#ifndef AppVersion
  #error AppVersion must be passed by the workflow
#endif
#ifndef StageDir
  #error StageDir must be passed by the workflow
#endif
#ifndef OutputDirPath
  #error OutputDirPath must be passed by the workflow
#endif

[Setup]
AppId=BuddyTools.MediaBuddy.V2
AppName=Media-Buddy
AppVersion={#AppVersion}
AppPublisher=Buddy Tools
AppPublisherURL=https://buddytools.de/
AppSupportURL=https://buddytools.de/media-buddy-v2/
DefaultDirName={localappdata}\Programs\Media-Buddy
DefaultGroupName=Media-Buddy
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\Media-Buddy.exe
SetupIconFile={#StageDir}\app\assets\media_buddy_icon.ico
OutputDir={#OutputDirPath}
OutputBaseFilename=Media-Buddy-{#AppVersion}-windows-x64-Setup
VersionInfoVersion={#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
; Do not remove any user data directory on update or uninstall.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[CustomMessages]
english.InstallMissingTools=Offer download and installation of missing external tools (recommended)
german.InstallMissingTools=Download und Installation fehlender Zusatzprogramme anbieten (empfohlen)

[Tasks]
Name: "installtools"; Description: "{cm:InstallMissingTools}"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\Media-Buddy.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Media-Buddy"; Filename: "{app}\Media-Buddy.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Media-Buddy"; Filename: "{app}\Media-Buddy.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-B ""{app}\app\tool_setup.py"" {language}"; WorkingDir: "{app}"; Tasks: installtools; Flags: skipifsilent waituntilterminated runasoriginaluser
Filename: "{app}\Media-Buddy.exe"; Description: "{cm:LaunchProgram,Media-Buddy}"; Flags: nowait postinstall skipifsilent
