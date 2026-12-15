"""Runs first in every ZipDeck program (import it before anything else).

* In the installed Windows app: lets the bundled Python find its DLLs and Tcl/Tk.
* On any start-up failure: shows a visible message and writes a log file, instead
  of the program silently vanishing (a windowed program has no console).
"""
import os
import sys
import traceback

_keep = []


def _setup() -> None:
    if os.name != "nt":
        return
    base = os.path.dirname(os.path.abspath(sys.executable))
    libbin = os.path.join(base, "Library", "bin")
    if os.path.isdir(libbin) and hasattr(os, "add_dll_directory"):
        try:
            _keep.append(os.add_dll_directory(libbin))
        except OSError:
            pass
    lib = os.path.join(base, "Library", "lib")
    for var, sub in (("TCL_LIBRARY", "tcl8.6"), ("TK_LIBRARY", "tk8.6")):
        path = os.path.join(lib, sub)
        if os.path.isdir(path):
            os.environ[var] = path
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ZipDeck.App")
    except Exception:
        pass


def log_path() -> str:
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(root, "ZipDeck")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return ""
    return os.path.join(folder, "error.log")


def fatal(what: str, exc: BaseException = None) -> None:
    """Tell the user something went wrong, keep a log, and exit."""
    detail = ""
    if exc is not None:
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    path = log_path()
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"--- {what}\n{detail}\n")
        except OSError:
            pass
    short = f"{what}\n\n{type(exc).__name__}: {exc}" if exc is not None else what
    if path:
        short += f"\n\nDetails were saved to:\n{path}"
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, short, "ZipDeck", 0x10)
        except Exception:
            pass
    else:
        print(short, file=sys.stderr)
    raise SystemExit(1)


_setup()
