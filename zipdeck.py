#!/usr/bin/env python3
"""ZipDeck - extract a ZIP archive in place.

A normal extractor needs room for the archive AND everything inside it.
ZipDeck extracts the archive from the end and cuts each finished part off the
archive file, so the space the archive gives back is reused for the next files.

    python zipdeck.py check   game.zip        # will it fit? changes nothing
    python zipdeck.py extract game.zip        # extract in place (archive is consumed)
    python zipdeck.py extract game.zip --keep-archive   # normal extraction
    python zipdeck.py restore game.zip        # give up: turn what is left into a valid ZIP

How it stays safe:
  1. The ZIP index (central directory) is saved to "<archive>.zipdeck" first.
  2. A batch of files is written, fsync'ed and renamed into place.
  3. Only then is the archive truncated to where that batch began.
A crash at any point leaves every file either in the output folder or still
inside the archive, never in neither. Run the same command again to resume.

Standard library only. Python 3.9+.
"""
from __future__ import annotations

try:
    import zd_bootstrap  # noqa: F401  (must stay first; only matters in the Windows app)
except ImportError:  # single-file use
    pass

import argparse
import base64
import errno
import getpass
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import stat
import struct
import sys
import time
import zipfile
import zlib
from dataclasses import dataclass

try:
    import lzma

    _LZMA_ERRORS: tuple = (lzma.LZMAError,)
except ImportError:  # pragma: no cover
    _LZMA_ERRORS = ()

__version__ = "0.6.0"

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_SPACE = 3
EXIT_DAMAGED = 4
EXIT_PASSWORD = 5
EXIT_INTERRUPTED = 130

STATE_SUFFIX = ".zipdeck"
PART_SUFFIX = ".zipdeck-part"
CHUNK = 1 << 20
DEFAULT_KEEP_FREE = 100 * 10**6
MAX_BATCH_BYTES = 256 * 2**20
MAX_BATCH_FILES = 500
SUPPORTED_METHODS = {
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
    zipfile.ZIP_BZIP2,
    zipfile.ZIP_LZMA,
}
DAMAGE_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError) + _LZMA_ERRORS

STOP = {"requested": False}


class ZipDeckError(Exception):
    def __init__(self, message: str, code: int = EXIT_FAIL):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

_UNITS = {
    "b": 1, "kb": 10**3, "mb": 10**6, "gb": 10**9, "tb": 10**12,
    "kib": 2**10, "mib": 2**20, "gib": 2**30, "tib": 2**40,
}


def parse_size(text: str) -> int:
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*([A-Za-z]*)\s*", text)
    if not m:
        raise ValueError(f"not a size: {text!r}")
    unit = (m.group(2) or "B").lower()
    if unit not in _UNITS:
        raise ValueError(f"unknown unit in {text!r}")
    return int(float(m.group(1)) * _UNITS[unit])


def human(n: float) -> str:
    n = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if abs(n) < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def _noop(*_a, **_k) -> None:
    pass


def free_space(path: str) -> int:
    """Free bytes on the disk holding `path` (tests replace this)."""
    return shutil.disk_usage(path).free


def nearest_existing(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def same_device(a: str, b: str) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def fsync_dir(path: str) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _retry(func, *args):
    """Windows antivirus/indexers briefly lock new files; retry a few times."""
    for attempt in range(40):
        try:
            return func(*args)
        except PermissionError:
            if os.name != "nt" or attempt == 39:
                raise
            time.sleep(0.15)


def replace_file(src: str, dst: str) -> None:
    _retry(os.replace, src, dst)


def remove_file(path: str) -> None:
    _retry(os.remove, path)


def write_atomic(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    replace_file(tmp, path)
    fsync_dir(os.path.dirname(path))


def classify(exc: BaseException, name: str = "") -> ZipDeckError:
    """Turn a low-level exception into a ZipDeckError with the right exit code."""
    if isinstance(exc, ZipDeckError):
        return exc
    prefix = f"{name}: " if name else ""
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return ZipDeckError(
            f"{prefix}ran out of disk space. Progress is saved; free some space "
            "and run the same command again.", EXIT_SPACE)
    if isinstance(exc, RuntimeError) and "password" in str(exc).lower():
        return ZipDeckError(f"{prefix}wrong password", EXIT_PASSWORD)
    if isinstance(exc, DAMAGE_ERRORS) or (isinstance(exc, OSError) and exc.errno is None):
        return ZipDeckError(
            f"{prefix}damaged data ({exc}). The archive keeps this file; nothing "
            "that is not safely extracted was deleted.", EXIT_DAMAGED)
    return ZipDeckError(f"{prefix}{exc}", EXIT_FAIL)


# --------------------------------------------------------------------------
# ZIP structures
# --------------------------------------------------------------------------

class JoinedFile:
    """Read-only view: the first `split` bytes of a real file, then `tail` from memory.

    Lets zipfile read an archive whose central directory has already been cut
    off, using the index saved in the progress file.
    """

    def __init__(self, real, split: int, tail: bytes):
        self.real = real
        self.split = split
        self.tail = tail
        self.size = split + len(tail)
        self.pos = 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            pos = offset
        elif whence == 1:
            pos = self.pos + offset
        elif whence == 2:
            pos = self.size + offset
        else:
            raise ValueError("bad whence")
        if pos < 0:
            raise OSError(errno.EINVAL, "negative seek")
        self.pos = pos
        return pos

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = max(self.size - self.pos, 0)
        parts = []
        while n > 0 and self.pos < self.size:
            if self.pos < self.split:
                self.real.seek(self.pos)
                chunk = self.real.read(min(n, self.split - self.pos))
                if not chunk:
                    raise OSError(errno.EIO, "archive is shorter than expected")
            else:
                start = self.pos - self.split
                chunk = self.tail[start:start + n]
            parts.append(chunk)
            n -= len(chunk)
            self.pos += len(chunk)
        return b"".join(parts)

    def close(self) -> None:
        pass


def build_tail(records: list, split: int) -> bytes:
    """Central directory + end record for `records`, as if the CD started at `split`."""
    cd = b"".join(records)
    n, cd_size = len(records), len(cd)
    if n >= 0xFFFF or split + cd_size >= 0xFFFFFFFF:
        z64 = struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n, n, cd_size, split)
        loc = struct.pack("<IIQI", 0x07064B50, 0, split + cd_size, 1)
        eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 0xFFFF, 0xFFFF,
                           0xFFFFFFFF, 0xFFFFFFFF, 0)
        return cd + z64 + loc + eocd
    return cd + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, n, n, cd_size, split, 0)


def read_cd_records(fp, start: int, count: int) -> list:
    """Slice the raw central-directory records out of the archive."""
    fp.seek(start)
    recs = []
    for _ in range(count):
        head = fp.read(46)
        if len(head) != 46 or head[:4] != b"PK\x01\x02":
            raise ZipDeckError("the ZIP index is damaged", EXIT_DAMAGED)
        n, m, k = struct.unpack("<HHH", head[28:34])
        rest = fp.read(n + m + k)
        if len(rest) != n + m + k:
            raise ZipDeckError("the ZIP index is damaged", EXIT_DAMAGED)
        recs.append(head + rest)
    return recs


def verify_records(recs: list, infos: list) -> None:
    for rec, info in zip(recs, infos):
        raw_off = struct.unpack("<I", rec[42:46])[0]
        if raw_off != 0xFFFFFFFF and raw_off != info.header_offset:
            raise ZipDeckError(
                "data before the ZIP (for example a self-extracting stub) is not "
                "supported yet", EXIT_FAIL)


def signature(info: zipfile.ZipInfo) -> tuple:
    return (info.filename, info.header_offset, info.CRC, info.file_size,
            info.compress_size, info.compress_type, info.flag_bits)


def local_data_start(fp, info: zipfile.ZipInfo) -> int:
    fp.seek(info.header_offset)
    hdr = fp.read(30)
    if len(hdr) != 30 or hdr[:4] != b"PK\x03\x04":
        raise ZipDeckError(f"{info.filename}: bad local header", EXIT_DAMAGED)
    name_len, extra_len = struct.unpack("<HH", hdr[26:30])
    return info.header_offset + 30 + name_len + extra_len


# --------------------------------------------------------------------------
# progress file (holds the ZIP index once it is no longer inside the archive)
# --------------------------------------------------------------------------

def state_path(archive: str) -> str:
    return archive + STATE_SUFFIX


def zipdeck_home() -> str:
    return os.environ.get("ZIPDECK_HOME") or os.path.join(os.path.expanduser("~"), ".zipdeck")


def mac_key() -> bytes:
    """Per-user secret. Progress files are signed with it so a file that arrives
    next to a downloaded archive cannot steer where ZipDeck writes."""
    home = zipdeck_home()
    path = os.path.join(home, "key")
    try:
        os.makedirs(home, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            with open(path, "rb") as f:
                return f.read()
        key = os.urandom(32)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key
    except OSError as exc:
        raise ZipDeckError(f"cannot use the ZipDeck key folder {home}: {exc}", EXIT_FAIL) from None


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def encode_state(state: dict) -> bytes:
    mac = hmac.new(mac_key(), _canon(state), hashlib.sha256).hexdigest()
    return json.dumps({"mac": mac, "body": state}, separators=(",", ":")).encode()


def load_state(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            doc = json.loads(f.read())
        state, mac = doc["body"], doc["mac"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ZipDeckError(f"{path}: progress file is unreadable", EXIT_DAMAGED) from None
    good = hmac.new(mac_key(), _canon(state), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(mac), good):
        raise ZipDeckError(
            f"{path} was not made by this user on this computer, so ZipDeck will not "
            "follow it", EXIT_DAMAGED)
    if state.get("v") != 1:
        raise ZipDeckError(f"{path}: unknown progress file version", EXIT_DAMAGED)
    return state


def make_state(archive: str, out_root: str, overwrite: bool, cd_start: int,
               recs: list, infos: list) -> dict:
    return {
        "v": 1,
        "archive": os.path.basename(archive),
        "cd_start": cd_start,
        "out": out_root,
        "overwrite": bool(overwrite),
        "cd": base64.b64encode(b"".join(recs)).decode("ascii"),
        "lens": [len(r) for r in recs],
        "offs": [i.header_offset for i in infos],
    }


def remaining_records(state: dict, limit: int) -> list:
    cd = base64.b64decode(state["cd"])
    recs, pos = [], 0
    for ln, off in zip(state["lens"], state["offs"]):
        if off < limit:
            recs.append(cd[pos:pos + ln])
        pos += ln
    return recs


def find_cut(state: dict, size: int, f) -> int:
    """Where the archive's data region ends now (the last cut), found from the
    archive itself so a half-finished `restore` is also understood."""
    cd_start = state["cd_start"]
    cd = base64.b64decode(state["cd"])
    if size >= cd_start:
        f.seek(cd_start)
        if f.read(len(cd)) == cd:
            return cd_start  # nothing has been cut yet
    for c in sorted({o for o in state["offs"] if o < cd_start}, reverse=True):
        if c > size:
            continue
        tail = build_tail(remaining_records(state, c), c)
        f.seek(c)
        have = f.read(min(size - c, len(tail) + 1))
        if tail.startswith(have):
            return c
    raise ZipDeckError(
        "the archive does not match its progress file (it was changed after the "
        "extraction started)", EXIT_DAMAGED)


# --------------------------------------------------------------------------
# entries and safety checks
# --------------------------------------------------------------------------

@dataclass
class Entry:
    info: zipfile.ZipInfo
    name: str
    offset: int
    data_end: int
    usize: int
    is_dir: bool
    dest: str


def safe_dest(root: str, name: str, is_dir: bool) -> str:
    if not name or "\x00" in name:
        raise ZipDeckError(f"unsafe name in archive: {name!r}", EXIT_DAMAGED)
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        raise ZipDeckError(f"absolute path in archive: {name!r}", EXIT_DAMAGED)
    parts = [p for p in re.split(r"[\\/]", name) if p not in ("", ".")]
    if ".." in parts or (os.name == "nt" and any(":" in p for p in parts)):
        raise ZipDeckError(f"path escapes the output folder: {name!r}", EXIT_DAMAGED)
    if not parts:
        if is_dir:
            return root
        raise ZipDeckError(f"unsafe name in archive: {name!r}", EXIT_DAMAGED)
    dest = os.path.join(root, *parts)
    if os.path.commonpath([root, dest]) != root:
        raise ZipDeckError(f"path escapes the output folder: {name!r}", EXIT_DAMAGED)
    return dest


def check_collisions(entries: list, root: str, overwrite: bool, resuming: bool) -> None:
    seen = {}
    for e in entries:
        key = os.path.normcase(e.dest)
        if key in seen and not (e.is_dir and seen[key].is_dir):
            raise ZipDeckError(
                f"{e.name!r}: the archive has two entries for the same path", EXIT_DAMAGED)
        seen[key] = e
    files = {os.path.normcase(e.dest) for e in entries if not e.is_dir}
    for e in entries:
        p = os.path.dirname(e.dest)
        while len(p) > len(root):
            if os.path.normcase(p) in files:
                raise ZipDeckError(
                    f"{e.name!r} needs a folder where the archive also has a file",
                    EXIT_DAMAGED)
            p = os.path.dirname(p)
    existing = []
    for e in entries:
        if not os.path.lexists(e.dest):
            continue
        if e.is_dir:
            if not os.path.isdir(e.dest):
                raise ZipDeckError(f"{e.dest} exists and is not a folder", EXIT_FAIL)
        else:
            if os.path.isdir(e.dest) and not os.path.islink(e.dest):
                raise ZipDeckError(
                    f"{e.dest} is a folder but the archive has a file there", EXIT_FAIL)
            if not (overwrite or resuming):
                existing.append(e.dest)
    if existing:
        shown = "\n  ".join(existing[:5])
        more = f"\n  ... and {len(existing) - 5} more" if len(existing) > 5 else ""
        raise ZipDeckError(
            f"these files already exist (use --overwrite to replace them):\n  {shown}{more}",
            EXIT_FAIL)


def build_entries(zf: zipfile.ZipFile, root: str, split: int, overwrite: bool,
                  resuming: bool) -> list:
    fp = zf.fp
    entries = []
    for info in zf.infolist():
        if info.compress_type not in SUPPORTED_METHODS:
            raise ZipDeckError(
                f"{info.filename}: compression method {info.compress_type} is not "
                "supported (AES-encrypted ZIPs use method 99)", EXIT_FAIL)
        if info.flag_bits & 0x40:
            raise ZipDeckError(f"{info.filename}: strong encryption is not supported", EXIT_FAIL)
        dest = safe_dest(root, info.filename, info.is_dir())
        start = local_data_start(fp, info)
        entries.append(Entry(info, info.filename, info.header_offset,
                             start + info.compress_size, info.file_size,
                             info.is_dir(), dest))
    entries.sort(key=lambda e: e.offset)
    for a, b in zip(entries, entries[1:]):
        if a.data_end > b.offset:
            raise ZipDeckError(
                f"{a.name}: overlaps the next entry (damaged or hostile archive)", EXIT_DAMAGED)
    if entries and entries[-1].data_end > split:
        raise ZipDeckError(f"{entries[-1].name}: runs into the ZIP index", EXIT_DAMAGED)
    check_collisions(entries, root, overwrite, resuming)
    return entries


# --------------------------------------------------------------------------
# job: an opened archive plus everything needed to extract it
# --------------------------------------------------------------------------

@dataclass
class Job:
    archive: str
    out_root: str
    consume: bool
    overwrite: bool
    resuming: bool
    zf: zipfile.ZipFile
    entries: list
    archive_size: int
    state: dict
    log: object
    quiet: bool
    fio: object = None

    def close(self) -> None:
        for obj in (self.zf, self.fio):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass


def default_output(archive: str) -> str:
    base = os.path.splitext(archive)[0]
    return base if base != archive else archive + "_extracted"


def open_zip(archive: str) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise ZipDeckError(
            f"not a ZIP archive, or damaged ({exc}). "
            "If an extraction was cut short, try 'restore'.", EXIT_DAMAGED) from None


def open_virtual(archive: str, state: dict, writable: bool):
    fio = open(archive, "r+b" if writable else "rb", buffering=0)
    try:
        size = os.fstat(fio.fileno()).st_size
        cut = find_cut(state, size, fio)
        joined = JoinedFile(fio, cut, build_tail(remaining_records(state, cut), cut))
        try:
            zf = zipfile.ZipFile(joined)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ZipDeckError(f"cannot rebuild the archive index ({exc})", EXIT_DAMAGED) from None
        return zf, fio, cut
    except BaseException:
        fio.close()
        raise


def ask_password() -> str:
    env = os.environ.get("ZIPDECK_PASSWORD")
    if env is not None:
        return env
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass("Password: ")
    raise ZipDeckError(
        "the archive is password protected; use --password or ZIPDECK_PASSWORD", EXIT_PASSWORD)


def drain(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
    with zf.open(info) as src:
        while src.read(CHUNK):
            pass


def load_job(archive: str, out, *, consume: bool, overwrite: bool, password,
             writable: bool, ask: bool, quiet: bool, log=None) -> Job:
    archive = os.path.abspath(archive)
    if log is None:
        log = _noop if quiet else print
    spath = state_path(archive)
    resuming = consume and os.path.exists(spath)
    if not consume and os.path.exists(spath):
        raise ZipDeckError(
            "an in-place extraction of this archive is unfinished. Run the same "
            "extract command to continue it, or 'zipdeck restore' to give up.", EXIT_FAIL)
    if not os.path.isfile(archive):
        raise ZipDeckError(f"{archive}: no such file", EXIT_FAIL)

    fio = None
    zf = None
    try:
        if resuming:
            state = load_state(spath)
            if state["archive"] != os.path.basename(archive):
                raise ZipDeckError("this progress file belongs to another archive", EXIT_DAMAGED)
            out_root = state["out"]
            if out and os.path.abspath(out) != out_root:
                raise ZipDeckError(
                    f"this extraction was started into {out_root}; resume it there "
                    "(omit -o) or run 'restore'", EXIT_FAIL)
            overwrite = state["overwrite"]
            zf, fio, split = open_virtual(archive, state, writable)
        else:
            out_root = os.path.abspath(out) if out else default_output(archive)
            zf = open_zip(archive)
            infos = zf.infolist()
            split = zf.start_dir
            state = {}
            if consume:
                with open(archive, "rb") as f:
                    recs = read_cd_records(f, split, len(infos))
                    f.seek(split)
                    if f.read(sum(len(r) for r in recs)) != b"".join(recs):
                        raise ZipDeckError(
                            "this archive's index has an unusual layout; ZipDeck will "
                            "not touch it", EXIT_FAIL)
                verify_records(recs, infos)
                state = make_state(archive, out_root, overwrite, split, recs, infos)
                if writable:
                    sigs = [signature(i) for i in infos]
                    zf.close()
                    zf, fio, split2 = open_virtual(archive, state, True)
                    if split2 != split or [signature(i) for i in zf.infolist()] != sigs:
                        raise ZipDeckError(
                            "ZipDeck cannot rebuild this archive's index exactly, so it "
                            "will not touch it", EXIT_FAIL)
        archive_size = os.path.getsize(archive)
        entries = build_entries(zf, out_root, split, overwrite, resuming)
        job = Job(archive, out_root, consume, overwrite, resuming, zf, entries,
                  archive_size, state, log, quiet, fio)
        enc = [e for e in entries if e.info.flag_bits & 1 and not e.is_dir]
        if enc and (password is not None or ask):
            if password is None:
                password = ask_password()
            zf.setpassword(password.encode("utf-8"))
            smallest = min(enc, key=lambda e: e.info.compress_size)
            try:
                drain(zf, smallest.info)
            except Exception:
                raise ZipDeckError("wrong password", EXIT_PASSWORD) from None
        return job
    except BaseException:
        if zf is not None:
            try:
                zf.close()
            except Exception:
                pass
        if fio is not None:
            fio.close()
        raise


# --------------------------------------------------------------------------
# planning
# --------------------------------------------------------------------------

@dataclass
class Plan:
    archive_size: int
    total: int
    need: int
    free: int
    keep_free: int
    side: int

    @property
    def fits(self) -> bool:
        return self.free - self.keep_free >= self.need


def peak_need(entries_sorted: list, archive_size: int, same_dev: bool) -> int:
    """Most extra disk the extraction needs, cutting after every single file."""
    extracted, cut_prev, need = 0, archive_size, 0
    for e in reversed(entries_sorted):
        freed = max(archive_size - cut_prev, 0) if same_dev else 0
        need = max(need, extracted + e.usize - freed)
        extracted += e.usize
        cut_prev = e.offset
    return need


def make_plan(job: Job, keep_free: int) -> Plan:
    probe = nearest_existing(job.out_root)
    free = free_space(probe)
    total = sum(e.usize for e in job.entries)
    side = 0
    if job.consume and not job.resuming:
        side = len(_canon(job.state)) + 200
    if job.consume:
        need = peak_need(job.entries, job.archive_size, same_device(probe, job.archive)) + side
    else:
        need = total
    return Plan(job.archive_size, total, need, free, keep_free, side)


def describe(plan: Plan, job: Job) -> None:
    log = job.log
    name = os.path.basename(job.archive)
    note = " (resuming)" if job.resuming else ""
    log(f"{name}  {human(plan.archive_size)} zip, {human(plan.total)} uncompressed "
        f"in {len(job.entries)} entries{note}")
    log(f"  output folder              {job.out_root}")
    log(f"  free space now             {human(plan.free)}")
    log(f"  normal extraction needs    {human(plan.total)}")
    if job.consume:
        log(f"  in-place extraction needs  {human(plan.need)} (+{human(plan.keep_free)} kept free)")


# --------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------

def finish_file(path: str, info: zipfile.ZipInfo) -> None:
    try:
        ts = time.mktime(tuple(info.date_time) + (0, 0, -1))
        os.utime(path, (ts, ts))
    except (OverflowError, ValueError, OSError):
        pass
    if info.create_system == 3:
        mode = info.external_attr >> 16
        if mode & 0o111 and not stat.S_ISLNK(mode):
            try:
                os.chmod(path, 0o755)  # never restores setuid/setgid bits
            except OSError:
                pass


def extract_entry(job: Job, e: Entry, root_real: str) -> None:
    if e.is_dir:
        os.makedirs(e.dest, exist_ok=True)
        return
    parent = os.path.dirname(e.dest)
    os.makedirs(parent, exist_ok=True)
    if os.path.commonpath([root_real, os.path.realpath(parent)]) != root_real:
        raise ZipDeckError(
            f"{e.name}: would be written outside the output folder (a link is in the way)",
            EXIT_DAMAGED)
    if os.path.isdir(e.dest) and not os.path.islink(e.dest):
        raise ZipDeckError(f"{e.dest} is a folder", EXIT_FAIL)
    tmp = e.dest + PART_SUFFIX
    try:
        written = 0
        with job.zf.open(e.info) as src, open(tmp, "wb") as dst:
            while True:
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > e.usize:
                    raise ZipDeckError(
                        f"{e.name}: larger than the archive says (damaged or hostile)",
                        EXIT_DAMAGED)
                dst.write(chunk)
            if written != e.usize:
                raise ZipDeckError(f"{e.name}: shorter than the archive says", EXIT_DAMAGED)
            dst.flush()
            os.fsync(dst.fileno())
        finish_file(tmp, e.info)
        replace_file(tmp, e.dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def process(job: Job, keep_free: int, max_batch_bytes: int, max_batch_files: int,
            progress=None) -> None:
    entries = sorted(job.entries, key=lambda e: e.offset)
    total_files = len(entries)
    total_bytes = sum(e.usize for e in entries)
    probe = nearest_existing(job.out_root)
    os.makedirs(job.out_root, exist_ok=True)
    root_real = os.path.realpath(job.out_root)
    done_files = done_bytes = 0
    tty = (progress is None and not job.quiet
           and sys.stdout is not None and sys.stdout.isatty())
    if progress:
        progress(0, total_files, 0, total_bytes)

    while entries:
        avail = free_space(probe) - keep_free
        batch, size = [], 0
        while entries and len(batch) < max_batch_files:
            e = entries[-1]
            if batch and (size + e.usize > avail or size + e.usize > max_batch_bytes):
                break
            if not batch and e.usize > avail:
                raise ZipDeckError(
                    f"not enough free space for {e.name} ({human(e.usize)} needed, "
                    f"{human(max(avail, 0))} available). Nothing was lost: free some "
                    "space and run the same command again.", EXIT_SPACE)
            batch.append(entries.pop())
            size += e.usize

        touched = set()
        current = None
        try:
            for current in batch:  # highest offset first
                extract_entry(job, current, root_real)
                touched.add(os.path.dirname(current.dest))
        except Exception as exc:
            raise classify(exc, current.name if current else "") from None
        for d in touched:
            fsync_dir(d)

        if job.consume:
            cut = batch[-1].offset  # lowest offset in the batch
            job.fio.truncate(cut)
            os.fsync(job.fio.fileno())

        done_files += len(batch)
        done_bytes += size
        if progress:
            progress(done_files, total_files, done_bytes, total_bytes)
        if tty:
            print(f"\r  {done_files}/{total_files} files, {human(done_bytes)}", end="", flush=True)
        if STOP["requested"] and entries:
            raise ZipDeckError(
                "paused. Run the same command again to continue.", EXIT_INTERRUPTED)
    if tty:
        print()

    if job.consume:
        job.zf.close()
        job.fio.close()
        job.fio = None
        remove_file(job.archive)
        fsync_dir(os.path.dirname(job.archive))
        remove_file(state_path(job.archive))
        fsync_dir(os.path.dirname(job.archive))
    job.log(f"Done: {done_files} entries ({human(done_bytes)}) extracted to {job.out_root}"
            + (". The archive was consumed." if job.consume else ". The archive was kept."))


def confirm(message: str) -> bool:
    if sys.stdin is None or not sys.stdin.isatty():
        raise ZipDeckError(
            "refusing to consume the archive without confirmation: pass -y, or "
            "--keep-archive for a normal extraction", EXIT_USAGE)
    return input(f"{message} [y/N] ").strip().lower() in ("y", "yes")


def extract_archive(archive: str, out=None, *, keep_archive: bool = False,
                    overwrite: bool = False, keep_free: int = DEFAULT_KEEP_FREE,
                    password=None, assume_yes: bool = False, quiet: bool = False,
                    max_batch_bytes: int = MAX_BATCH_BYTES,
                    max_batch_files: int = MAX_BATCH_FILES,
                    log=None, progress=None) -> None:
    archive = os.path.abspath(archive)
    if log is None:
        log = _noop if quiet else print
    spath = state_path(archive)
    if not keep_archive and os.path.exists(spath) and not os.path.exists(archive):
        os.remove(spath)
        log(f"{os.path.basename(archive)}: this extraction had already finished; cleaned up.")
        return
    job = load_job(archive, out, consume=not keep_archive, overwrite=overwrite,
                   password=password, writable=True, ask=True, quiet=quiet, log=log)
    try:
        plan = make_plan(job, keep_free)
        describe(plan, job)
        if not plan.fits:
            short = plan.need + keep_free - plan.free
            raise ZipDeckError(
                f"not enough free space: {human(short)} short. Nothing was changed."
                if not job.resuming else
                f"not enough free space: {human(short)} short. Progress is saved; free "
                "some space and run the same command again.", EXIT_SPACE)
        if job.consume and not job.resuming:
            if not assume_yes and not confirm("This consumes the archive as it extracts. Continue?"):
                raise ZipDeckError("cancelled", EXIT_FAIL)
            write_atomic(spath, encode_state(job.state))
        process(job, keep_free, max_batch_bytes, max_batch_files, progress)
    finally:
        job.close()


def analyze(archive: str, out=None, *, keep_archive: bool = False,
            keep_free: int = DEFAULT_KEEP_FREE, password=None) -> dict:
    """Space plan as plain data (used by the desktop app). Changes nothing."""
    job = load_job(archive, out, consume=not keep_archive, overwrite=True,
                   password=password, writable=False, ask=False, quiet=True)
    try:
        plan = make_plan(job, keep_free)
        return {
            "name": os.path.basename(job.archive), "archive_size": plan.archive_size,
            "total": plan.total, "entries": len(job.entries), "free": plan.free,
            "need": plan.need, "keep_free": keep_free, "fits": plan.fits,
            "short": max(plan.need + keep_free - plan.free, 0), "out": job.out_root,
            "resuming": job.resuming, "consume": job.consume,
        }
    finally:
        job.close()


def check_archive(archive: str, out=None, *, keep_archive: bool = False,
                  keep_free: int = DEFAULT_KEEP_FREE, password=None) -> int:
    job = load_job(archive, out, consume=not keep_archive, overwrite=True,
                   password=password, writable=False, ask=False, quiet=False)
    try:
        plan = make_plan(job, keep_free)
        describe(plan, job)
        if plan.fits:
            print("  verdict                    fits")
            return EXIT_OK
        print(f"  verdict                    does NOT fit ({human(plan.need + keep_free - plan.free)} short)")
        return EXIT_SPACE
    finally:
        job.close()


def restore_archive(archive: str, quiet: bool = False) -> None:
    log = _noop if quiet else print
    archive = os.path.abspath(archive)
    spath = state_path(archive)
    if not os.path.exists(spath):
        raise ZipDeckError("no unfinished extraction found for this archive", EXIT_FAIL)
    state = load_state(spath)
    if not os.path.exists(archive):
        os.remove(spath)
        log("The extraction had already finished; cleaned up.")
        return
    size = os.path.getsize(archive)
    with open(archive, "r+b") as f:
        cut = find_cut(state, size, f)
        if cut >= state["cd_start"]:
            os.remove(spath)
            log("Nothing had been removed from the archive; it is unchanged.")
            return
        recs = remaining_records(state, cut)
        if not recs:
            raise ZipDeckError(
                "every file was already extracted. Run the extract command again to "
                "finish and clean up.", EXIT_FAIL)
        f.seek(cut)
        f.write(build_tail(recs, cut))
        f.truncate()
        f.flush()
        os.fsync(f.fileno())
    os.remove(spath)
    fsync_dir(os.path.dirname(archive))
    log(f"Restored: {os.path.basename(archive)} is a normal ZIP again, holding the "
        f"{len(recs)} entries that were not extracted yet.")


def list_archive(archive: str) -> None:
    with open_zip(archive) as zf:
        for i in zf.infolist():
            print(f"{i.file_size:>14}  {i.filename}")


def test_archive(archive: str, password=None) -> None:
    with open_zip(archive) as zf:
        if password is not None:
            zf.setpassword(password.encode("utf-8"))
        try:
            bad = zf.testzip()
        except RuntimeError as exc:
            raise classify(exc) from None
        except Exception as exc:
            raise classify(exc) from None
    if bad:
        raise ZipDeckError(f"{bad}: failed its checksum", EXIT_DAMAGED)
    print(f"{os.path.basename(archive)}: all files read back correctly")


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zipdeck", description="Extract ZIP archives in place, using free space for the output only.")
    p.add_argument("--version", action="version", version=f"zipdeck {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, out=True):
        sp.add_argument("archives", nargs="+", metavar="ARCHIVE")
        if out:
            sp.add_argument("-o", "--output", help="output folder (default: a folder named after the archive)")
        sp.add_argument("--keep-free", type=parse_size, default=DEFAULT_KEEP_FREE, metavar="SIZE",
                        help="free space never used, e.g. 500MB or 10GB (default 100MB)")
        sp.add_argument("--password", help="password for encrypted ZIPs (or set ZIPDECK_PASSWORD)")

    c = sub.add_parser("check", help="see whether the archive will fit; changes nothing")
    common(c)
    c.add_argument("--keep-archive", action="store_true", help="plan a normal extraction")

    x = sub.add_parser("extract", aliases=["x"], help="extract, consuming the archive as it goes")
    common(x)
    x.add_argument("--keep-archive", action="store_true", help="normal extraction: archive is kept")
    x.add_argument("--overwrite", action="store_true", help="replace files that already exist")
    x.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    x.add_argument("-q", "--quiet", action="store_true")

    r = sub.add_parser("restore", help="turn what is left of an interrupted archive into a valid ZIP")
    r.add_argument("archives", nargs="+", metavar="ARCHIVE")

    ls = sub.add_parser("list", help="list the files inside")
    ls.add_argument("archives", nargs="+", metavar="ARCHIVE")

    t = sub.add_parser("test", help="read every file and verify its checksum")
    t.add_argument("archives", nargs="+", metavar="ARCHIVE")
    t.add_argument("--password")
    return p


def _install_sigint() -> None:
    def handler(signum, frame):
        if STOP["requested"]:
            raise KeyboardInterrupt
        STOP["requested"] = True
        print("\nzipdeck: stopping after this batch (Ctrl+C again to quit now)", file=sys.stderr)
    try:
        signal.signal(signal.SIGINT, handler)
    except ValueError:  # not the main thread
        pass


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    _install_sigint()
    done = []
    for a in args.archives:
        STOP["requested"] = False
        try:
            if args.cmd == "check":
                rc = check_archive(a, args.output, keep_archive=args.keep_archive,
                                   keep_free=args.keep_free, password=args.password)
                if rc:
                    return rc
            elif args.cmd in ("extract", "x"):
                extract_archive(a, args.output, keep_archive=args.keep_archive,
                                overwrite=args.overwrite, keep_free=args.keep_free,
                                password=args.password, assume_yes=args.yes, quiet=args.quiet)
            elif args.cmd == "restore":
                restore_archive(a)
            elif args.cmd == "list":
                list_archive(a)
            elif args.cmd == "test":
                test_archive(a, args.password)
            done.append(a)
        except ZipDeckError as exc:
            print(f"zipdeck: {os.path.basename(a)}: {exc}", file=sys.stderr)
            if len(args.archives) > 1:
                rest = args.archives[len(done) + 1:]
                print(f"  finished: {len(done)}, stopped at: {os.path.basename(a)}, "
                      f"not started: {len(rest)}", file=sys.stderr)
            return exc.code
        except KeyboardInterrupt:
            print("\nzipdeck: interrupted. Run the same command to continue.", file=sys.stderr)
            return EXIT_INTERRUPTED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
