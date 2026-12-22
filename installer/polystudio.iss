; PolyStudio — Smart Universal Windows Installer (Inno Setup 6)
; Features:
;   1. Bilingual EN / RU interface (auto-selects OS language; defaults to English on non-Russian locales).
;   2. Auto-detects NVIDIA GPU via nvidia-smi -> selects CUDA 13 (GTX 16 / RTX 20-50) or CUDA 12 (GTX 10 Pascal).
;   3. Warns on unsupported Maxwell/Kepler cards and outdated NVIDIA drivers.
;   4. Inspects target install dir & Windows registry for already-installed components and versions:
;      - PolyStudio UI, built-in tools & tokenizer (app_version.json)
;      - strata-poly Engine & CUDA branch (BUILD.json)
;      - Portable Python 3.12 + packages (.runtime_manifest.json)
;      - CUDA Runtime DLLs (.cuda_manifest.json)
;      - Microsoft Edge WebView2 Runtime (Registry)
;      Offers selective updates only for missing/outdated components while preserving chats/ and pc_profile.json.

#define MyAppName "PolyStudio"
#define MyAppVersion "1.1.0"
#define MyEngineVersion "0.1.66"
#define MyRuntimeVersion "3.12-2026.12.22"
#define MyPublisher "Akim Khokhlov"
#define StageDir "..\dist\stage"

[Setup]
AppId={{8F6C2B41-3E7A-4F8B-A9D2-5E1B9C7F210A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyPublisher}
DefaultDirName={localappdata}\PolyStudio
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=PolyStudio-Setup
SetupIconFile=..\chat_ui\assets\app_icon.ico
UninstallDisplayIcon={app}\PolyStudio.exe
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=no
ShowLanguageDialog=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
english.TaskDesktopIcon=Create a desktop shortcut for {#MyAppName}
english.TaskIconsGroup=Additional shortcuts:
english.UninstallShortcut=Uninstall {#MyAppName}
english.LaunchAfterInstall=Launch {#MyAppName} after installation
russian.TaskDesktopIcon=Создать ярлык «{#MyAppName}» на рабочем столе
russian.TaskIconsGroup=Дополнительные ярлыки:
russian.UninstallShortcut=Удалить {#MyAppName}
russian.LaunchAfterInstall=Запустить {#MyAppName} после установки

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktopIcon}"; GroupDescription: "{cm:TaskIconsGroup}"

[Files]
; 1. PolyStudio App, built-in tools, terminal/serve, Qwen4 tokenizer & expert-profile
Source: "{#StageDir}\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: ShouldInstallApp

; 2. Portable Python 3.12 + pip packages
Source: "{#StageDir}\python\*"; DestDir: "{app}\terminal\python"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: ShouldInstallRuntime

; 3. CUDA 13 Engine + DLLs (GTX 16 / RTX 20 / 30 / 40 / 50)
Source: "{#StageDir}\cuda13\engine-poly\*"; DestDir: "{app}\terminal\engine-poly"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: ShouldInstallCuda13Engine
Source: "{#StageDir}\cuda13\cuda13_libs\*"; DestDir: "{app}\terminal\cuda13_libs"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: ShouldInstallCuda13Libs

; 4. CUDA 12 Engine + DLLs (GTX 10-series Pascal sm_61)
Source: "{#StageDir}\cuda12\engine-poly-cuda12\*"; DestDir: "{app}\terminal\engine-poly-cuda12"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: ShouldInstallCuda12Engine
Source: "{#StageDir}\cuda12\cuda12_libs\*"; DestDir: "{app}\terminal\cuda12_libs"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: ShouldInstallCuda12Libs

[InstallDelete]
; Clean up deprecated v1.0.0 stylesheets moved under chat_ui\assets\css\ in v1.1.0
Type: files; Name: "{app}\chat_ui\assets\ag_ui.css"; Check: ShouldInstallApp
Type: files; Name: "{app}\chat_ui\assets\base.css"; Check: ShouldInstallApp

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\PolyStudio.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\PolyStudio.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{group}\{cm:UninstallShortcut}"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\PolyStudio.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchAfterInstall}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\PolyStudio.exe"; WorkingDir: "{app}"; Flags: nowait skipifnotsilent; Check: ShouldAutoLaunchSilent

[Code]
var
  DetectPage: TWizardPage;
  GpuSummaryMemo: TNewMemo;
  ComponentsList: TNewCheckListBox;
  RadioCuda13: TNewRadioButton;
  RadioCuda12: TNewRadioButton;

  DetectedGpuName: string;
  DetectedVramMb: Integer;
  DetectedDriverMajor: Integer;
  DetectedDriverStr: string;
  DetectedCudaBranch: Integer; // 13, 12, or 0 (unsupported/unknown)
  WebView2Version: string;

  // Component checkbox indices
  IdxApp: Integer;
  IdxRuntime: Integer;
  IdxEngine: Integer;
  IdxCudaLibs: Integer;

function L(const Ru, En: string): string;
begin
  if ActiveLanguage = 'russian' then
    Result := Ru
  else
    Result := En;
end;

function ExtractJsonString(const Content, Key: string): string;
var
  Pattern, Sub: string;
  P, Q: Integer;
begin
  Result := '';
  Pattern := '"' + Key + '"';
  P := Pos(Pattern, Content);
  if P = 0 then Exit;
  Sub := Copy(Content, P + Length(Pattern), Length(Content));
  P := Pos(':', Sub);
  if P = 0 then Exit;
  Sub := Trim(Copy(Sub, P + 1, Length(Sub)));
  if (Length(Sub) > 0) and (Sub[1] = '"') then
  begin
    Sub := Copy(Sub, 2, Length(Sub));
    Q := Pos('"', Sub);
    if Q > 0 then
      Result := Copy(Sub, 1, Q - 1);
  end;
end;

function ReadTextFileSimple(const FileName: string): string;
var
  Ansi: AnsiString;
begin
  Result := '';
  if FileExists(FileName) and LoadStringFromFile(FileName, Ansi) then
    Result := String(Ansi);
end;

function DetectWebView2(): string;
var
  Ver: string;
begin
  Result := '';
  if RegQueryStringValue(HKLM64, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0') then
  begin
    Result := Ver;
    Exit;
  end;
  if RegQueryStringValue(HKLM32, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0') then
  begin
    Result := Ver;
    Exit;
  end;
  if RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0') then
  begin
    Result := Ver;
    Exit;
  end;
end;

procedure DetectNvidiaGpu();
var
  TmpFile, CmdArgs, OutStr, Line, P1, P2, P3, UpperGpu: string;
  ResultCode, Comma1, Comma2, DotPos: Integer;
begin
  DetectedGpuName := '';
  DetectedVramMb := 0;
  DetectedDriverMajor := 0;
  DetectedDriverStr := '';
  DetectedCudaBranch := 13;

  TmpFile := ExpandConstant('{tmp}\ps_gpu_probe.txt');
  DeleteFile(TmpFile);
  CmdArgs := '/C nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits > "' + TmpFile + '" 2>nul';
  if Exec(ExpandConstant('{cmd}'), CmdArgs, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    OutStr := Trim(ReadTextFileSimple(TmpFile));
    if OutStr <> '' then
    begin
      if Pos(#13, OutStr) > 0 then Line := Copy(OutStr, 1, Pos(#13, OutStr) - 1)
      else if Pos(#10, OutStr) > 0 then Line := Copy(OutStr, 1, Pos(#10, OutStr) - 1)
      else Line := OutStr;

      Comma1 := Pos(',', Line);
      if Comma1 > 0 then
      begin
        P1 := Trim(Copy(Line, 1, Comma1 - 1));
        Line := Copy(Line, Comma1 + 1, Length(Line));
        Comma2 := Pos(',', Line);
        if Comma2 > 0 then
        begin
          P2 := Trim(Copy(Line, 1, Comma2 - 1));
          P3 := Trim(Copy(Line, Comma2 + 1, Length(Line)));
        end else
        begin
          P2 := Trim(Line);
          P3 := '';
        end;
        DetectedGpuName := P1;
        DetectedVramMb := StrToIntDef(P2, 0);
        DetectedDriverStr := P3;
        DotPos := Pos('.', P3);
        if DotPos > 0 then
          DetectedDriverMajor := StrToIntDef(Copy(P3, 1, DotPos - 1), 0)
        else
          DetectedDriverMajor := StrToIntDef(P3, 0);
      end;
    end;
  end;
  DeleteFile(TmpFile);

  UpperGpu := Uppercase(DetectedGpuName);
  if UpperGpu = '' then
  begin
    DetectedCudaBranch := 13;
  end else if (Pos('GTX 10', UpperGpu) > 0) or (Pos('GT 10', UpperGpu) > 0) or (Pos('TITAN XP', UpperGpu) > 0) or (Pos('TITAN X (PASCAL)', UpperGpu) > 0) or (Pos('TESLA P', UpperGpu) > 0) or (Pos('QUADRO P', UpperGpu) > 0) then
  begin
    DetectedCudaBranch := 12;
  end else if (Pos('GTX 9', UpperGpu) > 0) or (Pos('GTX 7', UpperGpu) > 0) or (Pos('GTX 6', UpperGpu) > 0) or (Pos('GT 7', UpperGpu) > 0) then
  begin
    DetectedCudaBranch := 0;
  end else
  begin
    DetectedCudaBranch := 13;
  end;
end;

function SelectedCudaBranch(): Integer;
begin
  if (RadioCuda12 <> nil) and RadioCuda12.Checked then
    Result := 12
  else
    Result := 13;
end;

procedure RefreshComponentStatus();
var
  AppDir, Content, CurAppName, CurAppVer, CurRtVer, CurEngVer, CurEngCuda, CurDllVer: string;
  Branch: Integer;
  NeedApp, NeedRt, NeedEng, NeedDll: Boolean;
  Summary: string;
  EngPath, DllManifest: string;
begin
  if (WizardForm <> nil) and (WizardForm.DirEdit <> nil) and (Trim(WizardForm.DirEdit.Text) <> '') then
    AppDir := Trim(WizardForm.DirEdit.Text)
  else
    AppDir := ExpandConstant('{localappdata}\PolyStudio');
  Branch := SelectedCudaBranch();

  // 1. App version check (also force update if upgrading from legacy PolyStrata Studio)
  Content := ReadTextFileSimple(AddBackslash(AppDir) + 'app_version.json');
  CurAppName := ExtractJsonString(Content, 'app');
  CurAppVer := ExtractJsonString(Content, 'version');
  NeedApp := (CurAppVer = '') or (CurAppVer <> '{#MyAppVersion}') or (CurAppName <> '{#MyAppName}') or (not FileExists(AddBackslash(AppDir) + 'PolyStudio.exe'));

  // 2. Python runtime check
  Content := ReadTextFileSimple(AddBackslash(AppDir) + 'terminal\python\.runtime_manifest.json');
  CurRtVer := ExtractJsonString(Content, 'runtime_version');
  NeedRt := (CurRtVer = '') or (CurRtVer <> '{#MyRuntimeVersion}') or (not FileExists(AddBackslash(AppDir) + 'terminal\python\pythonw.exe'));

  // 3. Engine check (matches selected CUDA branch)
  if Branch = 12 then
  begin
    EngPath := AddBackslash(AppDir) + 'terminal\engine-poly-cuda12\BUILD.json';
    DllManifest := AddBackslash(AppDir) + 'terminal\cuda12_libs\.cuda_manifest.json';
  end else
  begin
    EngPath := AddBackslash(AppDir) + 'terminal\engine-poly\BUILD.json';
    DllManifest := AddBackslash(AppDir) + 'terminal\cuda13_libs\.cuda_manifest.json';
  end;
  Content := ReadTextFileSimple(EngPath);
  CurEngVer := ExtractJsonString(Content, 'version');
  CurEngCuda := ExtractJsonString(Content, 'cuda');
  if Branch = 12 then
    NeedEng := (CurEngVer = '') or (CurEngVer <> '{#MyEngineVersion}') or (not FileExists(AddBackslash(AppDir) + 'terminal\engine-poly-cuda12\strata-poly.exe'))
  else
    NeedEng := (CurEngVer = '') or (CurEngVer <> '{#MyEngineVersion}') or (not FileExists(AddBackslash(AppDir) + 'terminal\engine-poly\strata-poly.exe'));

  // 4. CUDA runtime DLLs check
  Content := ReadTextFileSimple(DllManifest);
  CurDllVer := ExtractJsonString(Content, 'cuda_branch');
  NeedDll := (CurDllVer = '') or (CurDllVer <> IntToStr(Branch));

  ComponentsList.Items.Clear;

  if CurAppVer = '' then
    IdxApp := ComponentsList.AddCheckBox(
      L('PolyStudio UI + инструменты + токенизатор', 'PolyStudio UI + built-in tools + tokenizer'),
      L('Установить v{#MyAppVersion}', 'Install v{#MyAppVersion}'),
      0, True, True, False, True, nil)
  else if NeedApp then
    IdxApp := ComponentsList.AddCheckBox(
      L('PolyStudio UI + инструменты + токенизатор', 'PolyStudio UI + built-in tools + tokenizer'),
      L('Обновить: v', 'Update: v') + CurAppVer + ' -> v{#MyAppVersion}',
      0, True, True, False, True, nil)
  else
    IdxApp := ComponentsList.AddCheckBox(
      L('PolyStudio UI + инструменты + токенизатор', 'PolyStudio UI + built-in tools + tokenizer'),
      L('Актуален (v', 'Up to date (v') + CurAppVer + ')',
      0, False, True, False, True, nil);

  if CurRtVer = '' then
    IdxRuntime := ComponentsList.AddCheckBox(
      L('Автономный Python 3.12 + зависимости (pywebview, pypdf, pypdfium2, Pillow)', 'Portable Python 3.12 + dependencies (pywebview, pypdf, pypdfium2, Pillow)'),
      L('Установить v{#MyRuntimeVersion}', 'Install v{#MyRuntimeVersion}'),
      0, True, True, False, True, nil)
  else if NeedRt then
    IdxRuntime := ComponentsList.AddCheckBox(
      L('Автономный Python 3.12 + зависимости', 'Portable Python 3.12 + dependencies'),
      L('Обновить: ', 'Update: ') + CurRtVer + ' -> {#MyRuntimeVersion}',
      0, True, True, False, True, nil)
  else
    IdxRuntime := ComponentsList.AddCheckBox(
      L('Автономный Python 3.12 + зависимости', 'Portable Python 3.12 + dependencies'),
      L('Актуален (', 'Up to date (') + CurRtVer + ')',
      0, False, True, False, True, nil);

  if CurEngVer = '' then
    IdxEngine := ComponentsList.AddCheckBox(
      L('Движок strata-poly + Vision (ветка CUDA ', 'strata-poly engine + Vision (CUDA ') + IntToStr(Branch) + L(')', ' branch)'),
      L('Установить v{#MyEngineVersion}', 'Install v{#MyEngineVersion}'),
      0, True, True, False, True, nil)
  else if NeedEng then
    IdxEngine := ComponentsList.AddCheckBox(
      L('Движок strata-poly + Vision (ветка CUDA ', 'strata-poly engine + Vision (CUDA ') + IntToStr(Branch) + L(')', ' branch)'),
      L('Обновить: v', 'Update: v') + CurEngVer + ' -> v{#MyEngineVersion}',
      0, True, True, False, True, nil)
  else
    IdxEngine := ComponentsList.AddCheckBox(
      L('Движок strata-poly + Vision (ветка CUDA ', 'strata-poly engine + Vision (CUDA ') + IntToStr(Branch) + L(')', ' branch)'),
      L('Актуален (v', 'Up to date (v') + CurEngVer + ', CUDA ' + CurEngCuda + ')',
      0, False, True, False, True, nil);

  if NeedDll then
    IdxCudaLibs := ComponentsList.AddCheckBox(
      L('Библиотеки NVIDIA CUDA ', 'NVIDIA CUDA ') + IntToStr(Branch) + L(' (cuBLAS + Runtime DLL)', ' libraries (cuBLAS + Runtime DLLs)'),
      L('Установить / обновить', 'Install / update'),
      0, True, True, False, True, nil)
  else
    IdxCudaLibs := ComponentsList.AddCheckBox(
      L('Библиотеки NVIDIA CUDA ', 'NVIDIA CUDA ') + IntToStr(Branch) + L(' (cuBLAS + Runtime DLL)', ' libraries (cuBLAS + Runtime DLLs)'),
      L('Актуальны', 'Up to date'),
      0, False, True, False, True, nil);

  // Build hardware & system summary text
  if DetectedGpuName <> '' then
    Summary := L('Видеокарта: ', 'GPU: ') + DetectedGpuName + ' (' + IntToStr(DetectedVramMb) + L(' МБ VRAM), драйвер NVIDIA ', ' MB VRAM), NVIDIA driver ') + DetectedDriverStr + #13#10
  else
    Summary := L('Видеокарта NVIDIA не определена через nvidia-smi (выберите ветку вручную ниже).', 'NVIDIA GPU was not detected via nvidia-smi (select a CUDA branch manually below).') + #13#10;

  if DetectedCudaBranch = 0 then
    Summary := Summary + L('ВНИМАНИЕ: карты Maxwell (GTX 900) и Kepler (GTX 700) НЕ поддерживаются движком PolyStrata!', 'WARNING: Maxwell (GTX 900) and Kepler (GTX 700) GPUs are NOT supported by PolyStrata!') + #13#10
  else if Branch = 12 then
  begin
    Summary := Summary + L('Выбрана ветка: CUDA 12 для GTX 10-й серии (Pascal sm_61).', 'Selected branch: CUDA 12 for GTX 10-series (Pascal sm_61).') + #13#10;
    if (DetectedDriverMajor > 0) and (DetectedDriverMajor < 528) then
      Summary := Summary + L('ВНИМАНИЕ: драйвер NVIDIA ' + DetectedDriverStr + ' устарел – для CUDA 12 нужен >= 528 (рекомендуется >= 576).', 'WARNING: NVIDIA driver ' + DetectedDriverStr + ' is outdated — CUDA 12 requires >= 528 (>= 576 recommended).') + #13#10;
  end else
  begin
    Summary := Summary + L('Выбрана ветка: CUDA 13 для GTX 16 / RTX 20–50 (sm_75–sm_120).', 'Selected branch: CUDA 13 for GTX 16 / RTX 20–50 (sm_75–sm_120).') + #13#10;
    if (DetectedDriverMajor > 0) and (DetectedDriverMajor < 580) then
      Summary := Summary + L('ВНИМАНИЕ: драйвер NVIDIA ' + DetectedDriverStr + ' устарел – для CUDA 13 нужен драйвер >= 580.', 'WARNING: NVIDIA driver ' + DetectedDriverStr + ' is outdated — CUDA 13 requires driver >= 580.') + #13#10;
  end;

  if WebView2Version <> '' then
    Summary := Summary + L('Microsoft Edge WebView2 Runtime: установлен (v' + WebView2Version + ') – ОК.', 'Microsoft Edge WebView2 Runtime: installed (v' + WebView2Version + ') — OK.') + #13#10
  else
    Summary := Summary + L('ВНИМАНИЕ: Microsoft Edge WebView2 Runtime не найден – установите его с сайта Microsoft для запуска окна.', 'WARNING: Microsoft Edge WebView2 Runtime was not found — install it from Microsoft to launch the app window.') + #13#10;

  if DirExists(AddBackslash(AppDir) + 'chats') then
    Summary := Summary + L('Обнаружена существующая установка: ваши чаты (chats\) и настройки ПК (pc_profile.json) будут сохранены.', 'Existing installation detected: your chats (chats\) and PC profile (pc_profile.json) will be preserved.');

  GpuSummaryMemo.Text := Summary;
end;

procedure OnBranchRadioClick(Sender: TObject);
begin
  RefreshComponentStatus();
end;

procedure InitializeWizard();
var
  LblBranch: TNewStaticText;
  LblComps: TNewStaticText;
begin
  DetectNvidiaGpu();
  WebView2Version := DetectWebView2();

  DetectPage := CreateCustomPage(
    wpSelectDir,
    L('Диагностика видеокарты и проверка обновлений', 'GPU Detection & Component Selection'),
    L('Установщик определил вашу видеокарту и проверил, какие компоненты уже установлены.', 'Setup detected your GPU and checked which components are already installed.')
  );

  GpuSummaryMemo := TNewMemo.Create(DetectPage);
  GpuSummaryMemo.Parent := DetectPage.Surface;
  GpuSummaryMemo.Left := 0;
  GpuSummaryMemo.Top := 0;
  GpuSummaryMemo.Width := DetectPage.SurfaceWidth;
  GpuSummaryMemo.Height := 86;
  GpuSummaryMemo.ReadOnly := True;
  GpuSummaryMemo.ScrollBars := ssVertical;

  LblBranch := TNewStaticText.Create(DetectPage);
  LblBranch.Parent := DetectPage.Surface;
  LblBranch.Left := 0;
  LblBranch.Top := 94;
  LblBranch.Caption := L('Ветка движка CUDA (выбрана автоматически по видеокарте):', 'CUDA engine branch (auto-selected for your GPU):');
  LblBranch.Font.Style := [fsBold];

  RadioCuda13 := TNewRadioButton.Create(DetectPage);
  RadioCuda13.Parent := DetectPage.Surface;
  RadioCuda13.Left := 8;
  RadioCuda13.Top := 114;
  RadioCuda13.Width := DetectPage.SurfaceWidth - 16;
  RadioCuda13.Caption := L('CUDA 13 – GTX 16 / RTX 20 / 30 / 40 / 50 (рекомендуется для современных карт)', 'CUDA 13 — GTX 16 / RTX 20 / 30 / 40 / 50 (recommended for modern GPUs)');

  RadioCuda12 := TNewRadioButton.Create(DetectPage);
  RadioCuda12.Parent := DetectPage.Surface;
  RadioCuda12.Left := 8;
  RadioCuda12.Top := 134;
  RadioCuda12.Width := DetectPage.SurfaceWidth - 16;
  RadioCuda12.Caption := L('CUDA 12 – GTX 10-я серия Pascal (GTX 1060 6GB / 1070 / 1070 Ti / 1080 / 1080 Ti)', 'CUDA 12 — GTX 10-series Pascal (GTX 1060 6GB / 1070 / 1070 Ti / 1080 / 1080 Ti)');

  if DetectedCudaBranch = 12 then
    RadioCuda12.Checked := True
  else
    RadioCuda13.Checked := True;

  RadioCuda13.OnClick := @OnBranchRadioClick;
  RadioCuda12.OnClick := @OnBranchRadioClick;

  LblComps := TNewStaticText.Create(DetectPage);
  LblComps.Parent := DetectPage.Surface;
  LblComps.Left := 0;
  LblComps.Top := 162;
  LblComps.Caption := L('Компоненты к установке / обновлению (уже актуальные сняты автоматически):', 'Components to install / update (up-to-date items are unchecked automatically):');
  LblComps.Font.Style := [fsBold];

  ComponentsList := TNewCheckListBox.Create(DetectPage);
  ComponentsList.Parent := DetectPage.Surface;
  ComponentsList.Left := 0;
  ComponentsList.Top := 182;
  ComponentsList.Width := DetectPage.SurfaceWidth;
  ComponentsList.Height := DetectPage.SurfaceHeight - 186;
  ComponentsList.Flat := True;

  IdxApp := -1;
  IdxRuntime := -1;
  IdxEngine := -1;
  IdxCudaLibs := -1;
  RefreshComponentStatus();
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = DetectPage.ID then
  begin
    RefreshComponentStatus();
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = DetectPage.ID then
  begin
    if DetectedCudaBranch = 0 then
    begin
      if MsgBox(
          L('Обнаружена видеокарта ' + DetectedGpuName + ' (Maxwell/Kepler), которая НЕ поддерживается движком PolyStrata.' + #13#10 + 'Продолжить установку всё равно (например, для переноса или теста)?',
            'Detected GPU ' + DetectedGpuName + ' (Maxwell/Kepler), which is NOT supported by the PolyStrata engine.' + #13#10 + 'Continue installation anyway?'),
          mbConfirmation, MB_YESNO) = IDNO then
      begin
        Result := False;
        Exit;
      end;
    end;
  end;
end;

function IsItemCheckedSafe(Idx: Integer): Boolean;
begin
  if (ComponentsList = nil) or (Idx < 0) or (Idx >= ComponentsList.Items.Count) then
    Result := True
  else
    Result := ComponentsList.Checked[Idx];
end;

function ShouldInstallApp(): Boolean;
begin
  Result := IsItemCheckedSafe(IdxApp);
end;

function ShouldInstallRuntime(): Boolean;
begin
  Result := IsItemCheckedSafe(IdxRuntime);
end;

function ShouldInstallCuda13Engine(): Boolean;
begin
  Result := (SelectedCudaBranch() = 13) and IsItemCheckedSafe(IdxEngine);
end;

function ShouldInstallCuda13Libs(): Boolean;
begin
  Result := (SelectedCudaBranch() = 13) and IsItemCheckedSafe(IdxCudaLibs);
end;

function ShouldInstallCuda12Engine(): Boolean;
begin
  Result := (SelectedCudaBranch() = 12) and IsItemCheckedSafe(IdxEngine);
end;

function ShouldInstallCuda12Libs(): Boolean;
begin
  Result := (SelectedCudaBranch() = 12) and IsItemCheckedSafe(IdxCudaLibs);
end;

function ShouldAutoLaunchSilent(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if UpperCase(ParamStr(I)) = '/AUTOLAUNCH' then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if WizardSilent then
    RefreshComponentStatus();
  Result := '';
end;
