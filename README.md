# ZipDeck

Extract a ZIP archive **in place**: you only need free disk space for the extracted files,
not for the files *and* the archive. A 20 GB archive that unpacks to 20 GB normally needs
~40 GB free; ZipDeck extracts from the end of the archive and cuts each finished part off the
file, so the space is reused.

## Install (Windows)

1. Double-click **ZipDeck-Setup.exe**(it need to be buy from author). Windows asks **"Do you want to allow this app to make
   changes to your device?"**: click **Yes**. (ZipDeck installs for all users into
   `C:\Program Files\ZipDeck`, a folder normal programs cannot change.)
   The installer is not code-signed, so Windows will say "Unknown publisher", and SmartScreen may
   say "Windows protected your PC": click **More info**, then **Run anyway**.
2. Follow the wizard and choose your shortcuts and the right-click menu.
3. Open **ZipDeck** from the Start menu, or right-click any ZIP file and choose
   **Extract here with ZipDeck**.

Only the installer needs administrator permission. ZipDeck itself always runs as a normal user.
If you installed an earlier per-user version, the new installer removes it automatically.
Uninstall from Settings > Apps, like any other program.

## Publisher name and the SmartScreen warning

The installer and app carry the name **Navaneeth Raj U** in their file properties, and Windows
lists it as the Publisher under Settings > Apps. The blue "Windows protected your PC" box and the
permission box read the publisher from a **code-signing certificate**, not from file properties,
so they say "Unknown publisher" until the installer is signed.

* **On your own PC (free):** put `Sign-ZipDeck.bat` and `Sign-ZipDeck.ps1` next to
  `ZipDeck-Setup.exe` and double-click the `.bat`. It creates a certificate named
  "Navaneeth Raj U" whose key stays on your PC, trusts it on this PC only, and signs the installer.
  Repeat after every new installer. Other people's PCs still say "Unknown publisher".
  To undo: open "Manage computer certificates", delete "Navaneeth Raj U" from
  Trusted Root Certification Authorities and Trusted Publishers.
* **The installer only runs when signed.** At start-up `ZipDeck-Setup.exe` checks its own signature
  and refuses to run unless it is valid and from "Navaneeth Raj U" (so an unsigned or modified copy
  will not install). Sign every new installer first with `Sign-ZipDeck.bat`. This protects the installer
  file only; once installed, ZipDeck runs normally. To build an installer without this check, run
  `REQUIRE_SIGNATURE=0 windows/build.sh`.
* **For everyone:** buy a code-signing certificate from a certificate authority (yearly fee, ID
  check) and sign with it. A new certificate may still trigger SmartScreen until it builds reputation.

## Use

1. Choose a ZIP and press **Check space**.
2. Press **Extract**. The ZIP is used up as it extracts. Tick **Keep the archive** for a normal
   extraction that leaves the ZIP alone.

Stopped, crashed, restarted? Open ZipDeck on the same ZIP and press Extract again: it
continues where it stopped. **Do not delete `name.zip.zipdeck` while an extraction is
unfinished**: it holds the ZIP index, which is no longer inside the archive.

Command line (`<install folder>\bin\zipdeck.exe`, or `python zipdeck.py`):

    zipdeck check   game.zip
    zipdeck extract game.zip                 # archive is consumed
    zipdeck extract game.zip --keep-archive  # normal extraction
    zipdeck restore game.zip                 # give up: leftover becomes a valid ZIP
    zipdeck list|test game.zip

Options: `-o FOLDER`, `--keep-free 500MB`, `--overwrite`, `--password`, `-y`, `-q`.
Exit codes: 0 ok, 1 failure, 2 usage, 3 not enough space (nothing changed), 4 damaged or
hostile archive, 5 password, 130 paused.

If ZipDeck cannot start, it shows a message and saves details to
`%LOCALAPPDATA%\ZipDeck\error.log`.

## How it stays safe

1. The ZIP index is saved to a side file first (signed with a per-user key, so a progress
   file shipped next to a downloaded archive is never followed).
2. A batch of files is written, fsync'ed and renamed into place, every CRC-32 checked.
3. Only then is the archive truncated to where the batch began.

A crash at any point leaves each file extracted or still in the archive. Bad paths (`..`,
absolute), overlapping or duplicate entries and existing files are refused before anything
is deleted. Damage stops the run at that file, which stays in the archive.

## Limits

* ZIP only (no 7z, tar, RAR, split volumes); no self-extracting `.exe`; no AES-encrypted ZIPs
* The largest single file must fit in free space (no hole-punching of huge files yet)
* Single-threaded; symlink entries are written as small regular files
* Installer is unsigned

## Project layout

    zipdeck.py        engine + command line        zipdeck_gui.py   the window
    zd_bootstrap.py   start-up helper              test_zipdeck.py  tests
    windows/          build kit for the installer  assets/          icon

Run from source: `python zipdeck_gui.py` (Python 3.9+, standard library only).
Tests: `python -m unittest -v` (includes "crash at every fsync, then resume", an emulated full
disk, hostile paths, damaged data and `restore`).

## Rebuilding the installer

`windows/build.sh` builds `dist-installer/ZipDeck-Setup.exe` on Linux: it downloads a Windows
Python 3.12 + Tk from conda-forge, trims it, cross-compiles the two small launchers with
mingw-w64, checks that every DLL dependency is present, and packs everything with NSIS.
Needs `nsis`, `gcc-mingw-w64-x86-64`, `binutils-mingw-w64-x86-64` and
`pip install py-rattler pefile`.
