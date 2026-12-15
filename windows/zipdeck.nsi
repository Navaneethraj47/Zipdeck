; ZipDeck installer (NSIS). Built by windows/build.sh:
;   makensis -DVERSION=0.5.0 -DSTAGE=<staging dir> -DROOT=<project dir> -DOUTFILE=<exe> zipdeck.nsi
; Installs for all users into Program Files; Windows shows its administrator-permission prompt (UAC).
Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"

!ifndef VERSION
  !define VERSION "0.6.0"
!endif
!ifndef AUTHOR
  !define AUTHOR "Navaneeth Raj U"
!endif
!define /date YEAR "%Y"
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ZipDeck"
!define CTXKEY "Software\Classes\SystemFileAssociations\.zip\shell"

Name "ZipDeck"
OutFile "${OUTFILE}"
InstallDir "$PROGRAMFILES64\ZipDeck"
RequestExecutionLevel admin
ManifestDPIAware true
CRCCheck on
SetCompressor /SOLID lzma
SetCompressorDictSize 32
BrandingText "ZipDeck ${VERSION}  |  ${AUTHOR}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "ZipDeck"
VIAddVersionKey "CompanyName" "${AUTHOR}"
VIAddVersionKey "FileDescription" "ZipDeck installer"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright (c) ${YEAR} ${AUTHOR}"

!define MUI_ICON "${ROOT}/assets/zipdeck.ico"
!define MUI_UNICON "${ROOT}/assets/zipdeck.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Welcome to ZipDeck"
!define MUI_WELCOMEPAGE_TEXT "ZipDeck extracts ZIP archives in place, so you only need free disk space for the extracted files, not for the archive and the files together.$\r$\n$\r$\nZipDeck will be installed for all users of this computer. Windows will ask for your permission to do that.$\r$\n$\r$\nClick Next to continue."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Start ZipDeck now"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchAsUser

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP|MB_OK "ZipDeck needs 64-bit Windows."
    Abort
  ${EndIf}
!ifdef REQUIRE_SIGNATURE
  ; Refuse to run unless this installer carries a valid signature from the publisher.
  ; (Fails closed: if the check cannot run, the installer does not run.)
  InitPluginsDir
  File "/oname=$PLUGINSDIR\verify-signature.ps1" "${ROOT}/windows/verify-signature.ps1"
  nsExec::ExecToStack '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\verify-signature.ps1" "$EXEPATH" "${AUTHOR}"'
  Pop $0
  Pop $1
  StrCpy $1 $1 9
  ${If} $1 != "SIGNED_OK"
    MessageBox MB_ICONSTOP|MB_OK "This installer has not been signed with ${AUTHOR}'s certificate, so it will not run.$\r$\n$\r$\nTo sign it: put Sign-ZipDeck.bat next to this installer and double-click it. Then open the installer again."
    Abort
  ${EndIf}
!endif
  SetRegView 64
  SetShellVarContext all
  ReadRegStr $0 HKLM "Software\ZipDeck" "InstallDir"
  ${If} $0 != ""
    StrCpy $INSTDIR $0
  ${EndIf}
FunctionEnd

; The installer runs with administrator rights, but ZipDeck itself must not:
; ask Explorer to start it with the normal user's rights.
Function LaunchAsUser
  Exec '"$WINDIR\explorer.exe" "$INSTDIR\ZipDeck.exe"'
FunctionEnd

; An earlier ZipDeck (0.3) installed for the current user only. Remove it to avoid duplicates.
Function RemoveOldPerUser
  ReadRegStr $R0 HKCU "Software\ZipDeck" "InstallDir"
  ${If} $R0 != ""
  ${AndIf} ${FileExists} "$R0\Uninstall.exe"
    DetailPrint "Removing the earlier per-user installation..."
    ExecWait '"$R0\Uninstall.exe" /S _?=$R0'
    Delete "$R0\Uninstall.exe"
    RMDir "$R0"
  ${EndIf}
  DeleteRegKey HKCU "Software\ZipDeck"
  DeleteRegKey HKCU "${CTXKEY}\ZipDeck.Extract"
  DeleteRegKey HKCU "${CTXKEY}\ZipDeck.Keep"
  DeleteRegKey HKCU "${UNINSTKEY}"
FunctionEnd

Section "ZipDeck (required)" SecMain
  SectionIn RO
  Call RemoveOldPerUser
  SetOutPath "$INSTDIR"
  File "${STAGE}/ZipDeck.exe"
  File "${STAGE}/README.txt"
  SetOutPath "$INSTDIR\bin"
  File "${STAGE}/bin/zipdeck.exe"
  SetOutPath "$INSTDIR\app"
  File /r "${STAGE}/app/*.*"
  SetOutPath "$INSTDIR\runtime"
  File /r "${STAGE}/runtime/*.*"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  WriteRegStr HKLM "Software\ZipDeck" "InstallDir" "$INSTDIR"
  WriteRegStr HKLM "${UNINSTKEY}" "DisplayName" "ZipDeck"
  WriteRegStr HKLM "${UNINSTKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${UNINSTKEY}" "Publisher" "${AUTHOR}"
  WriteRegStr HKLM "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${UNINSTKEY}" "DisplayIcon" "$INSTDIR\ZipDeck.exe"
  WriteRegStr HKLM "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKLM "${UNINSTKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKLM "${UNINSTKEY}" "NoModify" 1
  WriteRegDWORD HKLM "${UNINSTKEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKLM "${UNINSTKEY}" "EstimatedSize" $0
SectionEnd

Section "Start menu shortcut" SecStart
  CreateShortcut "$SMPROGRAMS\ZipDeck.lnk" "$INSTDIR\ZipDeck.exe" "" "$INSTDIR\ZipDeck.exe" 0
SectionEnd

Section /o "Desktop shortcut" SecDesktop
  CreateShortcut "$DESKTOP\ZipDeck.lnk" "$INSTDIR\ZipDeck.exe" "" "$INSTDIR\ZipDeck.exe" 0
SectionEnd

Section "Right-click menu for ZIP files" SecMenu
  WriteRegStr HKLM "${CTXKEY}\ZipDeck.Extract" "" "Extract here with ZipDeck"
  WriteRegStr HKLM "${CTXKEY}\ZipDeck.Extract" "Icon" "$INSTDIR\ZipDeck.exe"
  WriteRegStr HKLM "${CTXKEY}\ZipDeck.Extract\command" "" '"$INSTDIR\ZipDeck.exe" "%1"'
  WriteRegStr HKLM "${CTXKEY}\ZipDeck.Keep" "" "Extract with ZipDeck (keep the ZIP)"
  WriteRegStr HKLM "${CTXKEY}\ZipDeck.Keep" "Icon" "$INSTDIR\ZipDeck.exe"
  WriteRegStr HKLM "${CTXKEY}\ZipDeck.Keep\command" "" '"$INSTDIR\ZipDeck.exe" --keep "%1"'
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} "The ZipDeck program."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecStart} "Adds ZipDeck to the Start menu."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} "Adds a ZipDeck icon to the desktop."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMenu} "Adds 'Extract here with ZipDeck' when you right-click a ZIP file."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Function un.onInit
  SetRegView 64
  SetShellVarContext all
FunctionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\ZipDeck.lnk"
  Delete "$DESKTOP\ZipDeck.lnk"
  DeleteRegKey HKLM "${CTXKEY}\ZipDeck.Extract"
  DeleteRegKey HKLM "${CTXKEY}\ZipDeck.Keep"
  DeleteRegKey HKLM "${UNINSTKEY}"
  DeleteRegKey HKLM "Software\ZipDeck"
  RMDir /r "$INSTDIR\runtime"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\bin"
  Delete "$INSTDIR\ZipDeck.exe"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
