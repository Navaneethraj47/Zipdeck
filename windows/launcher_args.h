/* Pure string helpers for the launchers (kept free of Windows headers so they can be unit tested). */
#ifndef LAUNCHER_ARGS_H
#define LAUNCHER_ARGS_H
#include <wchar.h>

/* Given the full command line, return a pointer to the arguments after the program name. */
static const wchar_t *skip_program(const wchar_t *cmd) {
    if (*cmd == L'"') {
        cmd++;
        while (*cmd && *cmd != L'"') cmd++;
        if (*cmd == L'"') cmd++;
    } else {
        while (*cmd && *cmd != L' ' && *cmd != L'\t') cmd++;
    }
    while (*cmd == L' ' || *cmd == L'\t') cmd++;
    return cmd;
}

/* Remove the last path component, in place ("C:\a\b\x.exe" -> "C:\a\b"). */
static void strip_last_component(wchar_t *path) {
    size_t n = wcslen(path);
    while (n > 0 && path[n - 1] != L'\\' && path[n - 1] != L'/') n--;
    if (n > 0) n--;
    path[n] = L'\0';
}
#endif
