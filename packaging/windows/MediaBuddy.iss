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
; Normal updates and silent uninstall never remove user data.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[CustomMessages]
english.InstallMissingTools=Offer download and installation of missing external tools (recommended)
german.InstallMissingTools=Download und Installation fehlender Zusatzprogramme anbieten (empfohlen)
english.UninstallShortcut=Uninstall Media-Buddy
german.UninstallShortcut=Media-Buddy deinstallieren
english.CleanupTitle=Media-Buddy - uninstall options
german.CleanupTitle=Media-Buddy - Deinstallationsoptionen
english.CleanupIntro=Media-Buddy will be uninstalled. Select any additional local data you want to permanently delete. Nothing is selected by default.
german.CleanupIntro=Media-Buddy wird deinstalliert. Wählen Sie aus, welche lokalen Daten zusätzlich dauerhaft gelöscht werden sollen. Standardmäßig ist nichts ausgewählt.
english.CleanupSettings=Settings, saved MQTT password, logs and cache
german.CleanupSettings=Einstellungen, gespeichertes MQTT-Kennwort, Logs und Cache
english.CleanupTools=External tools in the Media-Buddy user folder
german.CleanupTools=Zusatzprogramme im Media-Buddy-Benutzerordner
english.CleanupModels=Downloaded PhotoLab AI models
german.CleanupModels=Heruntergeladene PhotoLab-KI-Modelle
english.CleanupNote=Media files and separately installed tools are not removed. GUI settings are also shared with source-code installations.
german.CleanupNote=Mediendateien und separat installierte Programme bleiben erhalten. GUI-Einstellungen werden auch von Quellcode-Installationen genutzt.
english.CleanupContinue=Continue
german.CleanupContinue=Weiter
english.CleanupCancel=Cancel
german.CleanupCancel=Abbrechen
english.CleanupIncomplete=Some selected Media-Buddy data could not be removed. Remaining items:
german.CleanupIncomplete=Einige ausgewählte Media-Buddy-Daten konnten nicht gelöscht werden. Verbliebene Einträge:
english.CleanupCredential=Saved MQTT credential
german.CleanupCredential=Gespeichertes MQTT-Kennwort
english.CleanupRegistry=GUI settings in the registry
german.CleanupRegistry=GUI-Einstellungen in der Registry
english.CleanupRedirected=Media-Buddy user folder is a redirected folder; its contents were not touched.
german.CleanupRedirected=Der Media-Buddy-Benutzerordner ist ein umgeleiteter Ordner. Sein Inhalt wurde nicht verändert.

[Tasks]
Name: "installtools"; Description: "{cm:InstallMissingTools}"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\Media-Buddy.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Migrate the flat Start menu shortcut created by Build 01/02.
Type: files; Name: "{autoprograms}\Media-Buddy.lnk"

[Icons]
Name: "{group}\Media-Buddy"; Filename: "{app}\Media-Buddy.exe"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallShortcut}"; Filename: "{uninstallexe}"; WorkingDir: "{app}"
Name: "{autodesktop}\Media-Buddy"; Filename: "{app}\Media-Buddy.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-B ""{app}\app\tool_setup.py"" {language}"; WorkingDir: "{app}"; Tasks: installtools; Flags: skipifsilent waituntilterminated runasoriginaluser
Filename: "{app}\Media-Buddy.exe"; Description: "{cm:LaunchProgram,Media-Buddy}"; Flags: nowait postinstall skipifsilent


[Code]
var
  RemoveSettings, RemoveTools, RemoveModels: Boolean;
  CleanupFailures: String;

procedure AddFailure(const Item: String);
begin
  Log('Optional uninstall cleanup failed: ' + Item);
  CleanupFailures := CleanupFailures + #13#10 + Item;
end;

function IsRedirectedDirectory(const Path: String): Boolean;
var
  Info: TFindRec;
begin
  Result := False;
  if FindFirst(Path, Info) then
  begin
    try
      { FILE_ATTRIBUTE_REPARSE_POINT: includes junctions and symlinks. }
      Result := (Info.Attributes and $400) <> 0;
    finally
      FindClose(Info);
    end;
  end;
end;

function AddCleanupCheck(const Form: TSetupForm; const Text: String; Y: Integer): TNewCheckBox;
begin
  Result := TNewCheckBox.Create(Form);
  Result.Parent := Form;
  Result.Left := ScaleX(16);
  Result.Top := ScaleY(Y);
  Result.Width := ScaleX(460);
  Result.Height := ScaleY(24);
  Result.Caption := Text;
  Result.Checked := False;
end;

function InitializeUninstall(): Boolean;
var
  Form: TSetupForm;
  Intro, Note: TNewStaticText;
  SettingsCheck, ToolsCheck, ModelsCheck: TNewCheckBox;
  ContinueButton, CancelButton: TNewButton;
begin
  Result := True;
  RemoveSettings := False;
  RemoveTools := False;
  RemoveModels := False;
  CleanupFailures := '';
  { Silent uninstall is always non-destructive to user data. }
  if UninstallSilent then
    Exit;

  Form := CreateCustomForm(492, 242, True, True);
  try
    Form.Caption := CustomMessage('CleanupTitle');
    Form.Position := poScreenCenter;
    Form.BorderStyle := bsDialog;
    Intro := TNewStaticText.Create(Form);
    Intro.Parent := Form;
    Intro.Left := ScaleX(16);
    Intro.Top := ScaleY(14);
    Intro.Width := ScaleX(460);
    Intro.Height := ScaleY(50);
    Intro.AutoSize := False;
    Intro.WordWrap := True;
    Intro.Caption := CustomMessage('CleanupIntro');

    SettingsCheck := AddCleanupCheck(Form, CustomMessage('CleanupSettings'), 70);
    ToolsCheck := AddCleanupCheck(Form, CustomMessage('CleanupTools'), 98);
    ModelsCheck := AddCleanupCheck(Form, CustomMessage('CleanupModels'), 126);

    Note := TNewStaticText.Create(Form);
    Note.Parent := Form;
    Note.Left := ScaleX(16);
    Note.Top := ScaleY(157);
    Note.Width := ScaleX(460);
    Note.Height := ScaleY(36);
    Note.AutoSize := False;
    Note.WordWrap := True;
    Note.Caption := CustomMessage('CleanupNote');

    ContinueButton := TNewButton.Create(Form);
    ContinueButton.Parent := Form;
    ContinueButton.SetBounds(ScaleX(266), ScaleY(202), ScaleX(100), ScaleY(27));
    ContinueButton.Caption := CustomMessage('CleanupContinue');
    ContinueButton.ModalResult := mrOk;
    ContinueButton.Default := True;

    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.SetBounds(ScaleX(376), ScaleY(202), ScaleX(100), ScaleY(27));
    CancelButton.Caption := CustomMessage('CleanupCancel');
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;

    Result := Form.ShowModal = mrOk;
    if Result then
    begin
      RemoveSettings := SettingsCheck.Checked;
      RemoveTools := ToolsCheck.Checked;
      RemoveModels := ModelsCheck.Checked;
    end;
  finally
    Form.Free;
  end;
end;

procedure RemoveLocalFile(const Path: String);
begin
  if FileExists(Path) then
    if not DeleteFile(Path) then
      AddFailure(Path);
end;

procedure RemoveLocalDirectory(const Path: String);
begin
  { DelTree removes directory reparse points without following their targets. }
  if DirExists(Path) then
    if not DelTree(Path, True, True, True) then
      AddFailure(Path);
end;

{ Only the installed application/runtime trees are traversed. Never follow
  junctions or symlinks, and never delete unrelated nonempty directories. }
procedure RemoveProgramCaches(const Path: String);
var
  Info: TFindRec;
  Child: String;
begin
  if not DirExists(Path) then
    Exit;
  if IsRedirectedDirectory(Path) then
  begin
    AddFailure(Path);
    Exit;
  end;
  if FindFirst(AddBackslash(Path) + '*', Info) then
  begin
    try
      repeat
        if (Info.Name <> '.') and (Info.Name <> '..') and
           ((Info.Attributes and $10) <> 0) then
        begin
          Child := AddBackslash(Path) + Info.Name;
          if (Info.Attributes and $400) = 0 then
          begin
            if CompareText(Info.Name, '__pycache__') = 0 then
              RemoveLocalDirectory(Child)
            else
              RemoveProgramCaches(Child);
          end;
        end;
      until not FindNext(Info);
    finally
      FindClose(Info);
    end;
  end;
  { Cache removal can leave parents empty; preserve any unknown files. }
  RemoveDir(Path);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Root: String;
  ExitCode: Integer;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { Program caches are disposable even on ordinary/silent uninstall.
      Do not traverse redirected installations. }
    Root := ExpandConstant('{app}');
    if IsRedirectedDirectory(Root) then
      AddFailure(Root)
    else
    begin
      RemoveLocalDirectory(Root + '\__pycache__');
      RemoveProgramCaches(Root + '\app');
      RemoveProgramCaches(Root + '\runtime');
      RemoveDir(Root);
    end;
    if (CleanupFailures <> '') and not UninstallSilent then
      MsgBox(CustomMessage('CleanupIncomplete') + CleanupFailures, mbError, MB_OK);
    Exit;
  end;

  if CurUninstallStep = usUninstall then
  begin
    Root := ExpandConstant('{app}');
    if not IsRedirectedDirectory(Root) then
    begin
      RemoveLocalDirectory(Root + '\__pycache__');
      RemoveProgramCaches(Root + '\app');
      RemoveProgramCaches(Root + '\runtime');
    end;
    if UninstallSilent then
      Exit;
    if not (RemoveSettings or RemoveTools or RemoveModels) then
      Exit;

    { Use only the default installed-user directory, never paths from JSON
      settings, environment overrides, or external media libraries. }
    Root := ExpandConstant('{localappdata}\Media-Buddy');
    if IsRedirectedDirectory(Root) then
    begin
      AddFailure(CustomMessage('CleanupRedirected'));
      Exit;
    end;

    if RemoveSettings then
    begin
      { Remove the configured MQTT credential while the runtime still exists.
        A failure is reported without exposing credential data. }
      if FileExists(Root + '\Media-Buddy.json') then
      begin
        if not Exec(ExpandConstant('{app}\runtime\python.exe'),
          '-B "' + ExpandConstant('{app}\app\uninstall_credentials.py') + '"',
          ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) then
          AddFailure(CustomMessage('CleanupCredential'))
        else if ExitCode <> 0 then
          AddFailure(CustomMessage('CleanupCredential'));
      end;

      RemoveLocalFile(Root + '\Media-Buddy.json');
      RemoveLocalFile(Root + '\gui_language_settings.json');
      RemoveLocalFile(Root + '\wizard_gui_settings.json');
      RemoveLocalFile(Root + '\series_scraper_config.json');
      RemoveLocalFile(Root + '\movie_scraper_config.json');
      RemoveLocalFile(Root + '\musicvideo_scraper_config.json');
      RemoveLocalFile(Root + '\video_scraper_config.json');
      RemoveLocalFile(Root + '\PhotoLab.json');
      RemoveLocalFile(Root + '\last_processed_originals.json');
      RemoveLocalFile(Root + '\resource_groups.json');
      RemoveLocalFile(Root + '\media_source_catalog.json');
      RemoveLocalFile(Root + '\musicbrainz_artist_mbids.json');
      RemoveLocalDirectory(Root + '\photo_lab');
      RemoveLocalDirectory(Root + '\Log');
      RemoveLocalDirectory(Root + '\Cache');
      RemoveLocalDirectory(Root + '\__pycache__');

      if RegKeyExists(HKCU, 'Software\BuddyTools\Media-Buddy-V2') then
        if not RegDeleteKeyIncludingSubkeys(HKCU, 'Software\BuddyTools\Media-Buddy-V2') then
          AddFailure(CustomMessage('CleanupRegistry'));
    end;
    if RemoveTools then
      RemoveLocalDirectory(Root + '\Tools');
    if RemoveModels then
    begin
      RemoveLocalDirectory(Root + '\models');
      RemoveLocalFile(Root + '\photo_models.json');
    end;

    { Remove the root only if empty. Unknown files and folders are preserved. }
    if DirExists(Root) then
      RemoveDir(Root);
  end;

end;
