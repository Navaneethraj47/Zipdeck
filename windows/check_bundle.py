"""Static check of a Windows bundle: every DLL that any .exe/.dll/.pyd imports must be
inside the bundle or be a standard Windows system DLL. Prints problems; exit code 1 if any.
Usage: python check_bundle.py STAGE_DIR"""
import os
import sys

import pefile

SYSTEM = {
    "kernel32.dll", "kernelbase.dll", "user32.dll", "gdi32.dll", "gdi32full.dll", "win32u.dll",
    "advapi32.dll", "shell32.dll", "shlwapi.dll", "shcore.dll", "ole32.dll", "oleaut32.dll",
    "ws2_32.dll", "wsock32.dll", "crypt32.dll", "bcrypt.dll", "ncrypt.dll", "secur32.dll",
    "version.dll", "winmm.dll", "comdlg32.dll", "comctl32.dll", "imm32.dll", "msvcrt.dll",
    "ntdll.dll", "rpcrt4.dll", "iphlpapi.dll", "userenv.dll", "shfolder.dll", "setupapi.dll",
    "netapi32.dll", "uxtheme.dll", "dwmapi.dll", "mpr.dll", "psapi.dll", "pdh.dll",
    "winspool.drv", "oleacc.dll", "normaliz.dll", "cfgmgr32.dll", "wintrust.dll", "dnsapi.dll",
    "wldap32.dll", "ucrtbase.dll", "msimg32.dll", "powrprof.dll", "propsys.dll", "dbghelp.dll",
    "cabinet.dll", "wtsapi32.dll", "authz.dll", "api-ms-win-core-path-l1-1-0.dll",
}


def main(stage: str) -> int:
    present = {}
    modules = []
    for base, _dirs, files in os.walk(stage):
        for f in files:
            present.setdefault(f.lower(), []).append(base)
            if f.lower().endswith((".exe", ".dll", ".pyd")):
                modules.append(os.path.join(base, f))
    runtime = os.path.join(stage, "runtime")
    problems = 0
    for path in sorted(modules):
        try:
            pe = pefile.PE(path, fast_load=True)
            pe.parse_data_directories(directories=[
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
        except pefile.PEFormatError:
            continue
        entries = list(getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])) + list(getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", []))
        # where Windows (or the app's bootstrap) will look for this module's dependencies
        search = {os.path.dirname(path).lower(), runtime.lower(), os.path.join(runtime, "library", "bin").lower()}
        for e in entries:
            name = e.dll.decode("ascii", "replace").lower()
            if name.startswith(("api-ms-win-", "ext-ms-win-")) or name in SYSTEM:
                continue
            dirs = {d.lower() for d in present.get(name, [])}
            if not dirs & search:
                problems += 1
                print(f"MISSING {name}  (needed by {os.path.relpath(path, stage)})")
    print(f"checked {len(modules)} binaries: {'all dependencies resolved' if not problems else str(problems) + ' problem(s)'}")
    return 1 if problems else 0


sys.exit(main(sys.argv[1]))
