/*
 * ZipDeck launcher.
 *   ZipDeck.exe       (GUI)  -> runtime\pythonw.exe app\zipdeck_gui.py <args>
 *   bin\zipdeck.exe   (CLI)  -> runtime\python.exe  app\zipdeck.py     <args>
 * Build: windows/build.sh (cross-compiled with mingw-w64).
 */
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <stdio.h>
#include <strsafe.h>
#include <stdlib.h>
#include <wchar.h>
#include "launcher_args.h"

#ifdef CLI
#  define PYTHON_EXE L"python.exe"
#  define SCRIPT     L"zipdeck.py"
#else
#  define PYTHON_EXE L"pythonw.exe"
#  define SCRIPT     L"zipdeck_gui.py"
#endif

#define BIG 32768

static void fail(const wchar_t *text) {
#ifdef CLI
    fwprintf(stderr, L"zipdeck: %ls\n", text);
#else
    MessageBoxW(NULL, text, L"ZipDeck", MB_OK | MB_ICONERROR);
#endif
}

static BOOL exists(const wchar_t *path) {
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

#ifdef CLI
static BOOL WINAPI on_ctrl(DWORD type) {
    /* Ctrl+C goes to the Python child too; keep waiting for it instead of dying first. */
    return type == CTRL_C_EVENT || type == CTRL_BREAK_EVENT;
}
#endif

static int run(void) {
    wchar_t exe[BIG], base[BIG], python[BIG], script[BIG], path[BIG], msg[BIG];
    wchar_t *cmdline;
    const wchar_t *args;

    DWORD n = GetModuleFileNameW(NULL, exe, BIG);
    if (n == 0 || n >= BIG) { fail(L"Cannot find its own location."); return 1; }
    StringCchCopyW(base, BIG, exe);
    strip_last_component(base);          /* folder of this exe */
#ifdef CLI
    strip_last_component(base);          /* exe sits in <app>\bin */
#endif

    StringCchPrintfW(python, BIG, L"%ls\\runtime\\%ls", base, PYTHON_EXE);
    StringCchPrintfW(script, BIG, L"%ls\\app\\%ls", base, SCRIPT);
    if (!exists(python) || !exists(script)) {
        StringCchPrintfW(msg, BIG, L"ZipDeck's files are missing or damaged:\n%ls\n\nPlease reinstall ZipDeck.",
                 exists(python) ? script : python);
        fail(msg);
        return 1;
    }

    /* Tcl/Tk location for the bundled runtime. */
    StringCchPrintfW(path, BIG, L"%ls\\runtime\\Library\\lib\\tcl8.6", base);
    SetEnvironmentVariableW(L"TCL_LIBRARY", path);
    StringCchPrintfW(path, BIG, L"%ls\\runtime\\Library\\lib\\tk8.6", base);
    SetEnvironmentVariableW(L"TK_LIBRARY", path);

    args = skip_program(GetCommandLineW());
    size_t cap = wcslen(python) + wcslen(script) + wcslen(args) + 32;
    cmdline = (wchar_t *)malloc(sizeof(wchar_t) * cap);
    if (!cmdline) return 1;
    StringCchPrintfW(cmdline, cap, L"\"%ls\" -E -s \"%ls\" %ls", python, script, args);

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si);
    ZeroMemory(&pi, sizeof pi);
    si.cb = sizeof si;
    if (!CreateProcessW(python, cmdline, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) {
        StringCchPrintfW(msg, BIG, L"Could not start ZipDeck (Windows error %lu).\n\nPlease reinstall ZipDeck.",
                 (unsigned long)GetLastError());
        fail(msg);
        free(cmdline);
        return 1;
    }
    free(cmdline);
    CloseHandle(pi.hThread);

    DWORD code = 0;
#ifdef CLI
    SetConsoleCtrlHandler(on_ctrl, TRUE);
    WaitForSingleObject(pi.hProcess, INFINITE);
    GetExitCodeProcess(pi.hProcess, &code);
#else
    /* If the app dies within a few seconds, tell the user instead of vanishing silently. */
    if (WaitForSingleObject(pi.hProcess, 6000) == WAIT_OBJECT_0) {
        GetExitCodeProcess(pi.hProcess, &code);
        if (code != 0) {
            StringCchPrintfW(msg, BIG, L"ZipDeck could not start (exit code %lu).\n\n"
                     L"Try reinstalling it. Details, if any, are in:\n%%LOCALAPPDATA%%\\ZipDeck\\error.log",
                     (unsigned long)code);
            fail(msg);
        }
    }
    code = 0;
#endif
    CloseHandle(pi.hProcess);
    return (int)code;
}

#ifdef CLI
int main(void) { return run(); }
#else
int WINAPI WinMain(HINSTANCE h, HINSTANCE p, LPSTR c, int s) { (void)h; (void)p; (void)c; (void)s; return run(); }
#endif
