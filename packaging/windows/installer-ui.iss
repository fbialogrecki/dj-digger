// The wizard's look, included by installer.iss after DetectUpgrade has set IsUpgrade.
// An upgrade shows "Updating dj-digger" on the pages it does not skip; every interactive
// install gets a "Show more" panel on the Installing page with the five stages and a log.
// Brand colours apply only under the dark style: high contrast and /NOSTYLE keep the system's.
var
  StageState: array[0..4] of Integer;  // -2 waiting, -1 running, 0..99 copied percent, 100 done
  StageGlyph, StageName, StageStatus: array[0..4] of TNewStaticText;
  DetailsButton: TNewButton;
  DetailsLog: TNewMemo;
  NextLeft: Integer;
  NextMoved: Boolean;

// Report's stage names, case-insensitive; the message is 'Stage' + this name.
function StageKey(Index: Integer): String;
begin
  case Index of
    0: Result := 'Prepare';
    1: Result := 'Host';
    2: Result := 'Copy';
    3: Result := 'Shortcuts';
  else
    Result := 'Finish';
  end;
end;

function StageText(Index: Integer): String;
begin
  Result := CustomMessage('Stage' + StageKey(Index));
end;

function StateText(State: Integer): String;
begin
  if State = 100 then
    Result := CustomMessage('StageDone')
  else if State >= 0 then
    Result := IntToStr(State) + '%'
  else if State = -1 then
    Result := CustomMessage('StageRunning')
  else
    Result := CustomMessage('StageWaiting');
end;

procedure Tint(Control: TNewStaticText; Color: String);
begin
  if IsDarkInstallMode then
  begin
    Control.StyleElements := Control.StyleElements - [seFont];
    Control.Font.Color := StrToColor(Color);
  end;
end;

procedure ShowStage(Index: Integer);
begin
  if StageStatus[Index] = nil then
    Exit;
  StageStatus[Index].Caption := StateText(StageState[Index]);
  if StageState[Index] = -2 then
  begin
    StageGlyph[Index].Caption := #$25CB;
    Tint(StageGlyph[Index], '#a3a6ad');
  end
  else
  begin
    StageGlyph[Index].Caption := #$25CF;
    if StageState[Index] = 100 then
      Tint(StageGlyph[Index], '#ff2fa8')
    else
      Tint(StageGlyph[Index], '#ececef');
  end;
end;

procedure ScrollLog;
begin
  DetailsLog.SelStart := Length(DetailsLog.Text);
  SendMessage(DetailsLog.Handle, $00B7, 0, 0);  // EM_SCROLLCARET
end;

// Called by Report for interactive installs only: Percent is -1 started, 0..99 copied, 100 done.
procedure InstallerProgress(Stage: String; Percent: Integer);
var
  Index, I: Integer;
begin
  Index := -1;
  for I := 0 to 4 do
    if CompareText(Stage, StageKey(I)) = 0 then
      Index := I;
  if Index < 0 then
    Exit;
  StageState[Index] := Percent;
  ShowStage(Index);
  if ((Percent = -1) or (Percent = 100)) and (DetailsLog <> nil) then
  begin
    DetailsLog.Lines.Add(GetDateTimeString('hh:nn:ss', '-', ':') + '   ' + StageText(Index) + ': ' + StateText(Percent));
    ScrollLog;
  end;
  // Preparation and the host shutdown run on the Preparing page, which blocks while the host stops.
  if (Percent = -1) and (WizardForm.CurPageID = wpPreparing) then
  begin
    WizardForm.PageDescriptionLabel.Caption := StageText(Index) + #$2026;
    WizardForm.PageDescriptionLabel.Update;
  end;
end;

procedure ShowDetails(Shown: Boolean);
var
  I: Integer;
begin
  for I := 0 to 4 do
  begin
    StageGlyph[I].Visible := Shown;
    StageName[I].Visible := Shown;
    StageStatus[I].Visible := Shown;
  end;
  DetailsLog.Visible := Shown;
  if Shown then
  begin
    DetailsButton.Caption := CustomMessage('ShowLess');
    ScrollLog;
  end
  else
    DetailsButton.Caption := CustomMessage('ShowMore');
end;

procedure DetailsButtonClick(Sender: TObject);
begin
  ShowDetails(not DetailsLog.Visible);
end;

function NewLabel(Left, Top, Width: Integer; Alignment: TAlignment): TNewStaticText;
begin
  Result := TNewStaticText.Create(WizardForm);
  Result.AutoSize := False;
  Result.ShowAccelChar := False;
  Result.Alignment := Alignment;
  Result.SetBounds(Left, Top, Width, WizardForm.StatusLabel.Height);
  Result.Parent := WizardForm.InstallingPage;
end;

<event('InitializeWizard')>
procedure DesignWizard;
var
  I, Left, Top, Width, StatusWidth, Height: Integer;
begin
  if IsUpgrade then
    WizardForm.Caption := CustomMessage('UpdatingTitle');
  // /SILENT still shows the Installing page, but Report sends no stages to a silent wizard.
  if WizardSilent then
    Exit;
  // Laid out under the progress bar from the wizard's own scaled controls, so it follows DPI and font.
  Left := WizardForm.ProgressGauge.Left;
  Width := WizardForm.ProgressGauge.Width;
  DetailsButton := TNewButton.Create(WizardForm);
  DetailsButton.Caption := CustomMessage('ShowMore');
  DetailsButton.SetBounds(Left, WizardForm.ProgressGauge.Top + WizardForm.ProgressGauge.Height + ScaleY(12),
    WizardForm.CalculateButtonWidth([CustomMessage('ShowMore'), CustomMessage('ShowLess')]), WizardForm.NextButton.Height);
  DetailsButton.OnClick := @DetailsButtonClick;
  DetailsButton.Parent := WizardForm.InstallingPage;

  StatusWidth := WizardForm.CalculateButtonWidth([CustomMessage('StageWaiting'), CustomMessage('StageRunning'),
    CustomMessage('StageDone'), '100%']);
  Top := DetailsButton.Top + DetailsButton.Height + ScaleY(12);
  for I := 0 to 4 do
  begin
    StageState[I] := -2;
    StageGlyph[I] := NewLabel(Left, Top, ScaleX(16), taLeftJustify);
    StageName[I] := NewLabel(Left + ScaleX(20), Top, Width - ScaleX(20) - StatusWidth, taLeftJustify);
    StageName[I].Caption := StageText(I);
    StageStatus[I] := NewLabel(Left + Width - StatusWidth, Top, StatusWidth, taRightJustify);
    Tint(StageStatus[I], '#a3a6ad');
    ShowStage(I);
    Top := Top + WizardForm.StatusLabel.Height + ScaleY(4);
  end;

  DetailsLog := TNewMemo.Create(WizardForm);
  DetailsLog.ReadOnly := True;
  DetailsLog.ScrollBars := ssVertical;
  Top := Top + ScaleY(4);
  Height := WizardForm.InstallingPage.Height - Top;
  if Height < ScaleY(48) then
    Height := ScaleY(48);
  DetailsLog.SetBounds(Left, Top, Width, Height);
  if IsDarkInstallMode then
  begin
    DetailsLog.StyleElements := DetailsLog.StyleElements - [seClient, seFont];
    DetailsLog.Color := StrToColor('#141418');
    DetailsLog.Font.Color := StrToColor('#ececef');
  end;
  DetailsLog.Parent := WizardForm.InstallingPage;
  ShowDetails(False);
end;

<event('CurPageChanged')>
procedure ShowUpdatePage(CurPageID: Integer);
begin
  if NextMoved then
  begin
    WizardForm.NextButton.Left := NextLeft;
    NextMoved := False;
  end;
  if not IsUpgrade then
    Exit;
  WizardForm.PageNameLabel.Caption := CustomMessage('UpdatingTitle');
  WizardForm.PageDescriptionLabel.Caption := FmtMessage(CustomMessage('UpdatingDescription'), ['{#AppVersion}']);
  if CurPageID = wpReady then
  begin
    WizardForm.ReadyMemo.Visible := False;
    WizardForm.ReadyLabel.Caption := CustomMessage('UpdatingKeeps');
    WizardForm.AdjustLabelHeight(WizardForm.ReadyLabel);
    if not WizardSilent then
    begin
      // Out of sight, yet visible and enabled: installer.iss then queues BM_CLICK on it.
      NextLeft := WizardForm.NextButton.Left;
      NextMoved := True;
      WizardForm.NextButton.Left := WizardForm.NextButton.Parent.ClientWidth + ScaleX(8);
    end;
  end;
end;
