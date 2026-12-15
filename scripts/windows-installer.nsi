Unicode true
Name "PDF zu E-Rechnung"
OutFile "..\dist\PDF-zu-E-Rechnung-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\PDF-zu-E-Rechnung"
RequestExecutionLevel user
Icon "..\src\e_rechnung\app-icon.ico"
UninstallIcon "..\src\e_rechnung\app-icon.ico"
ShowInstDetails show
ShowUninstDetails show

Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

Section
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File /r "..\dist\PDF-zu-E-Rechnung\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\PDF zu E-Rechnung"
  CreateShortcut "$SMPROGRAMS\PDF zu E-Rechnung\PDF zu E-Rechnung.lnk" "$INSTDIR\PDF-zu-E-Rechnung.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDF-zu-E-Rechnung" "DisplayName" "PDF zu E-Rechnung"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDF-zu-E-Rechnung" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDF-zu-E-Rechnung" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDF-zu-E-Rechnung" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\PDF zu E-Rechnung\PDF zu E-Rechnung.lnk"
  RMDir "$SMPROGRAMS\PDF zu E-Rechnung"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDF-zu-E-Rechnung"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\PDF-zu-E-Rechnung.exe"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
