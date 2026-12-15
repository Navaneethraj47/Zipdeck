#!/usr/bin/env python3
"""ZipDeck desktop app.

    python zipdeck_gui.py                  # open the window
    python zipdeck_gui.py game.zip         # open with an archive chosen (used by the right-click menu)
    python zipdeck_gui.py --keep game.zip  # same, with "keep the archive" ticked
"""
from __future__ import annotations

import zd_bootstrap  # noqa: F401  (must stay first)

import math
import os
import queue
import sys
import threading

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError as _exc:  # pragma: no cover
    zd_bootstrap.fatal("ZipDeck could not load its window toolkit (Tk).", _exc)

import zipdeck


TRACK = "#0f3f4a"
TEETH_CLOSED = "#4f9aa8"
TEETH_OPEN = "#e8f7f9"
PULL = "#f5a623"
PULL_EDGE = "#b97500"


def _blend(a: str, b: str, t: float) -> str:
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(ca, cb))


def _rounded(canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


class ZipperBar(tk.Canvas):
    """Progress shown as a zipper: the pull slides along and unzips the teeth behind it.

    busy()      endless back-and-forth while something is being worked out
    set(pct)    glides to a percentage (0-100)
    reset()     closed zipper, pull at the start
    finish()    fully unzipped
    """
    HEIGHT = 46

    def __init__(self, master):
        style = ttk.Style()
        bg = style.lookup("TFrame", "background") or master.winfo_toplevel().cget("bg")
        super().__init__(master, height=self.HEIGHT, highlightthickness=0, bd=0, bg=bg)
        self.value = 0.0
        self.target = 0.0
        self.mode = "idle"
        self.phase = 0.0
        self._job = None
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Destroy>", lambda _e: self._cancel())

    # ---- control
    def busy(self) -> None:
        self.mode = "busy"
        self._kick()

    def set(self, percent: float) -> None:
        self.mode = "progress"
        self.target = max(0.0, min(1.0, percent / 100.0))
        self._kick()

    def reset(self) -> None:
        self.mode = "progress"
        self.target = 0.0
        self._kick()

    def finish(self) -> None:
        self.set(100)

    # ---- animation
    def _kick(self) -> None:
        if self._job is None:
            self._job = self.after(30, self._tick)

    def _cancel(self) -> None:
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _tick(self) -> None:
        self._job = None
        if self.mode == "busy":
            self.phase += 0.075
            self.value = 0.06 + 0.88 * (0.5 - 0.5 * math.cos(self.phase))
            self._draw()
            self._kick()
            return
        diff = self.target - self.value
        if abs(diff) < 0.002:
            self.value = self.target
            self._draw()
            return
        self.value += diff * 0.16
        self._draw()
        self._kick()

    # ---- drawing
    def _draw(self) -> None:
        self.delete("all")
        w, h = max(self.winfo_width(), 160), self.HEIGHT
        cy = h // 2
        _rounded(self, 2, 5, w - 2, h - 5, 17, fill=TRACK, outline="")
        x0, x1 = 50, w - 26
        pull = x0 + self.value * (x1 - x0)
        pitch, tw, th, sep, ramp = 10, 7, 8, 9.0, 44.0
        i = 0
        x = x0 - 24
        while x < x1 + 6:
            d = pull - x
            t = 0.0 if d <= 4 else min(1.0, (d - 4) / ramp)
            t = t * t * (3 - 2 * t)  # smooth opening behind the pull
            if t < 0.06:             # still zipped: teeth interlock
                color = TEETH_CLOSED
                if i % 2 == 0:
                    self.create_rectangle(x, cy - th, x + tw, cy + 1, fill=color, outline="")
                else:
                    self.create_rectangle(x, cy - 1, x + tw, cy + th, fill=color, outline="")
            else:                    # unzipped: two rows move apart
                s = sep * t
                color = _blend(TEETH_CLOSED, TEETH_OPEN, t)
                self.create_rectangle(x, cy - s - th + 2, x + tw, cy - s + 2, fill=color, outline="")
                self.create_rectangle(x, cy + s - 2, x + tw, cy + s + th - 2, fill=color, outline="")
            x += pitch
            i += 1
        # the pull: tab trailing behind a rounded slider
        _rounded(self, pull - 34, cy - 7, pull - 6, cy + 7, 6, fill=PULL, outline=PULL_EDGE)
        self.create_oval(pull - 28, cy - 3, pull - 18, cy + 3, fill=TRACK, outline=PULL_EDGE)
        _rounded(self, pull - 11, cy - 15, pull + 11, cy + 15, 7, fill=PULL, outline=PULL_EDGE, width=2)
        self.create_line(pull - 4, cy - 9, pull - 4, cy + 9, fill="#ffd58a", width=2)


def _dpi_aware() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


class App(tk.Tk):
    def __init__(self, archive=None, keep: bool = False):
        super().__init__()
        self.title(f"ZipDeck {zipdeck.__version__}")
        self.geometry("680x520")
        self.minsize(560, 440)
        icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "zipdeck.png")
        try:
            if os.path.exists(icon):
                self._icon = tk.PhotoImage(file=icon)
                self.iconphoto(True, self._icon)
        except tk.TclError:
            pass

        self.q: queue.Queue = queue.Queue()
        self.worker = None
        self.closing = False
        self.password = None
        self.last_action = None

        self.archive_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.keep_var = tk.BooleanVar(value=keep)
        self.overwrite_var = tk.BooleanVar(value=False)
        self.margin_var = tk.StringVar(value="100")
        self.status_var = tk.StringVar(value="Choose a ZIP archive to begin.")
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)
        if archive:
            self.set_archive(archive)
            self.run_check()

    # ---------------------------------------------------------------- layout
    def _build(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill="both", expand=True)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(8, weight=1)

        ttk.Label(root, text="Archive").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(root, textvariable=self.archive_var).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(root, text="Browse…", command=self.browse_archive).grid(row=0, column=2)

        ttk.Label(root, text="Extract to").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(root, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Button(root, text="Browse…", command=self.browse_out).grid(row=1, column=2)

        ttk.Checkbutton(root, text="Keep the archive (normal extraction, needs more free space)",
                        variable=self.keep_var, command=self.on_option_change
                        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Checkbutton(root, text="Replace files that already exist",
                        variable=self.overwrite_var).grid(row=3, column=0, columnspan=3, sticky="w")

        margin = ttk.Frame(root)
        margin.grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 8))
        ttk.Label(margin, text="Always keep this much disk free (MB):").pack(side="left")
        ttk.Spinbox(margin, from_=0, to=100000, increment=50, width=7,
                    textvariable=self.margin_var).pack(side="left", padx=6)

        buttons = ttk.Frame(root)
        buttons.grid(row=5, column=0, columnspan=3, sticky="ew")
        self.check_btn = ttk.Button(buttons, text="Check space", command=self.run_check)
        self.check_btn.pack(side="left")
        self.extract_btn = ttk.Button(buttons, text="Extract", command=self.run_extract)
        self.extract_btn.pack(side="left", padx=8)
        self.stop_btn = ttk.Button(buttons, text="Pause", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")

        self.bar = ZipperBar(root)
        self.bar.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(12, 4))
        ttk.Label(root, textvariable=self.status_var, wraplength=620, justify="left"
                  ).grid(row=7, column=0, columnspan=3, sticky="w")

        logframe = ttk.Frame(root)
        logframe.grid(row=8, column=0, columnspan=3, sticky="nsew", pady=(12, 0))
        logframe.columnconfigure(0, weight=1)
        logframe.rowconfigure(0, weight=1)
        self.log = tk.Text(logframe, height=10, wrap="word", state="disabled")
        sb = ttk.Scrollbar(logframe, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

    # --------------------------------------------------------------- helpers
    def add_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def browse_archive(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose a ZIP archive",
            filetypes=[("ZIP archives", "*.zip"), ("All files", "*.*")])
        if path:
            self.set_archive(path)
            self.run_check()

    def browse_out(self) -> None:
        path = filedialog.askdirectory(title="Extract to")
        if path:
            self.out_var.set(os.path.normpath(path))

    def set_archive(self, path: str) -> None:
        path = os.path.abspath(path)
        self.archive_var.set(path)
        self.out_var.set(zipdeck.default_output(path))
        self.password = None

    def on_option_change(self) -> None:
        if self.archive_var.get().strip():
            self.run_check()

    def options(self):
        archive = self.archive_var.get().strip().strip('"')
        if not archive:
            messagebox.showinfo("ZipDeck", "Choose a ZIP archive first.")
            return None
        try:
            margin = int(float(self.margin_var.get() or "0") * 1_000_000)
        except ValueError:
            messagebox.showinfo("ZipDeck", "The free-space margin must be a number of MB.")
            return None
        return {
            "archive": archive,
            "out": self.out_var.get().strip().strip('"') or None,
            "keep": self.keep_var.get(),
            "overwrite": self.overwrite_var.get(),
            "margin": margin,
        }

    def set_busy(self, busy: bool) -> None:
        for b in (self.check_btn, self.extract_btn):
            b.configure(state="disabled" if busy else "normal")
        self.stop_btn.configure(state="normal" if busy and self.last_action == "extract" else "disabled")

    # --------------------------------------------------------------- actions
    def run_check(self) -> None:
        opts = self.options()
        if opts and not self.busy():
            self.start("check", opts)

    def run_extract(self) -> None:
        opts = self.options()
        if not opts or self.busy():
            return
        resuming = os.path.exists(zipdeck.state_path(os.path.abspath(opts["archive"])))
        if not opts["keep"] and not resuming:
            ok = messagebox.askyesno(
                "Extract in place",
                "ZipDeck will extract the files and use up the archive as it goes, so that "
                "you only need free space for the extracted files.\n\n"
                "If you want to keep the ZIP file, press No and tick "
                "\"Keep the archive\".\n\nUse up the archive?")
            if not ok:
                return
        self.start("extract", opts)

    def stop(self) -> None:
        zipdeck.STOP["requested"] = True
        self.status_var.set("Pausing after the current batch of files… (safe: you can continue later)")

    def busy(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def start(self, action: str, opts: dict) -> None:
        self.last_action = action
        self.last_opts = opts
        zipdeck.STOP["requested"] = False
        self.set_busy(True)
        self.bar.busy()
        self.status_var.set("Checking…" if action == "check" else "Extracting…")
        target = self._work_check if action == "check" else self._work_extract
        self.worker = threading.Thread(target=target, args=(opts, self.password), daemon=True)
        self.worker.start()

    # ------------------------------------------------------- worker threads
    def _work_check(self, o, password) -> None:
        try:
            info = zipdeck.analyze(o["archive"], o["out"], keep_archive=o["keep"],
                                   keep_free=o["margin"], password=password)
            self.q.put(("check", info))
        except zipdeck.ZipDeckError as exc:
            self.q.put(("error", exc.code, str(exc)))
        except Exception as exc:  # unexpected
            self.q.put(("error", zipdeck.EXIT_FAIL, f"{type(exc).__name__}: {exc}"))

    def _work_extract(self, o, password) -> None:
        try:
            zipdeck.extract_archive(
                o["archive"], o["out"], keep_archive=o["keep"], overwrite=o["overwrite"],
                keep_free=o["margin"], password=password, assume_yes=True,
                log=lambda m: self.q.put(("log", m)),
                progress=lambda d, t, b, tb: self.q.put(("progress", d, t, b, tb)))
            self.q.put(("done",))
        except zipdeck.ZipDeckError as exc:
            self.q.put(("error", exc.code, str(exc)))
        except Exception as exc:
            self.q.put(("error", zipdeck.EXIT_FAIL, f"{type(exc).__name__}: {exc}"))

    # ----------------------------------------------------------- UI updates
    def poll(self) -> None:
        try:
            while True:
                self.handle(self.q.get_nowait())
        except queue.Empty:
            pass
        if self.closing and not self.busy():
            self.destroy()
            return
        self.after(100, self.poll)

    def finish_busy(self) -> None:
        self.set_busy(False)

    def handle(self, msg) -> None:
        kind = msg[0]
        if kind == "log":
            self.add_log(msg[1])
        elif kind == "progress":
            _, d, t, b, tb = msg
            pct = (100.0 * b / tb) if tb else (100.0 * d / t if t else 0.0)
            self.bar.set(pct)
            self.status_var.set(f"Extracting… {pct:.0f}%  ·  {d} of {t} files, "
                                f"{zipdeck.human(b)} of {zipdeck.human(tb)}")
        elif kind == "check":
            self.finish_busy()
            self.bar.reset()
            self.show_check(msg[1])
        elif kind == "done":
            self.finish_busy()
            self.bar.finish()
            self.status_var.set("Finished. Your files are in the output folder.")
            if messagebox.askyesno("ZipDeck", "Extraction finished.\n\nOpen the output folder?"):
                self.open_folder(self.out_var.get().strip() or zipdeck.default_output(self.archive_var.get()))
        elif kind == "error":
            self.finish_busy()
            self.handle_error(msg[1], msg[2])

    def show_check(self, i: dict) -> None:
        mode = "in-place" if i["consume"] else "normal"
        lines = [
            f"{i['name']}: {zipdeck.human(i['archive_size'])} zip, {zipdeck.human(i['total'])} "
            f"inside, {i['entries']} entries" + (" (an earlier extraction can be continued)" if i["resuming"] else ""),
            f"Free space now: {zipdeck.human(i['free'])}.  {mode.capitalize()} extraction needs "
            f"{zipdeck.human(i['need'])} (+{zipdeck.human(i['keep_free'])} kept free).",
        ]
        for line in lines:
            self.add_log(line)
        if i["fits"]:
            self.status_var.set("It fits. " + lines[1])
        else:
            self.status_var.set(f"Not enough free space: {zipdeck.human(i['short'])} short. "
                                "Free some space, or choose another output folder.")

    def handle_error(self, code: int, text: str) -> None:
        if code == zipdeck.EXIT_PASSWORD:
            pw = simpledialog.askstring("Password", "This archive is password protected.\nPassword:",
                                        show="*", parent=self)
            if pw:
                self.password = pw
                self.start(self.last_action, self.last_opts)
                return
            self.status_var.set("A password is needed.")
            return
        if code == zipdeck.EXIT_INTERRUPTED:
            self.status_var.set("Paused. Press Extract to continue where it stopped.")
            self.add_log(text)
            return
        self.status_var.set(text.splitlines()[0] if text else "Something went wrong.")
        self.add_log(text)
        if self.last_action == "extract":
            messagebox.showerror("ZipDeck", text)

    def open_folder(self, path: str) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                os.system(f'open "{path}"')
            else:
                os.system(f'xdg-open "{path}" >/dev/null 2>&1 &')
        except OSError:
            pass

    def on_close(self) -> None:
        if self.busy():
            if not messagebox.askyesno(
                    "ZipDeck", "An extraction is running. Pause it and close?\n\n"
                    "This is safe: open ZipDeck again later to continue."):
                return
            zipdeck.STOP["requested"] = True
            self.closing = True
            self.status_var.set("Pausing…")
        else:
            self.destroy()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    keep = "--keep" in argv
    paths = [a for a in argv if not a.startswith("--")]
    _dpi_aware()
    try:
        App(paths[0] if paths else None, keep).mainloop()
    except Exception as exc:  # pragma: no cover
        zd_bootstrap.fatal("ZipDeck stopped unexpectedly.", exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
