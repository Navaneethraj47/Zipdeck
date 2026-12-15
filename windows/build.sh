#!/bin/bash
# Builds dist-installer/ZipDeck-Setup.exe on Linux.
# Needs: nsis, gcc-mingw-w64-x86-64, binutils-mingw-w64-x86-64, python3 with py-rattler and pefile.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
WORK="$ROOT/windows/_work"
STAGE="$WORK/stage"
M=x86_64-w64-mingw32
VERSION=$(python3 -c "import re;print(re.search(r'__version__ = \"([^\"]+)\"',open('zipdeck.py').read()).group(1))")
VER_COMMA="${VERSION//./,},0"
REQUIRE_SIGNATURE="${REQUIRE_SIGNATURE:-1}"   # 1 = the installer refuses to run unless it is signed
AUTHOR="${AUTHOR:-Navaneeth Raj U}"   # shown as the publisher in file properties and Apps list

echo "== ZipDeck $VERSION"
python3 -m unittest >/dev/null 2>&1 && echo "tests: ok" || { echo "tests failed"; exit 1; }

rm -rf "$STAGE"; mkdir -p "$STAGE/bin" "$STAGE/app/assets" "$WORK/obj"

if [ ! -d "$WORK/runtime-full" ]; then
  echo "== downloading Windows Python runtime"
  python3 windows/fetch_runtime.py "$WORK/runtime-full"
fi
echo "== staging runtime"
cp -a "$WORK/runtime-full" "$STAGE/runtime"
sh windows/trim_runtime.sh "$STAGE/runtime"

echo "== compiling launchers"
for kind in gui cli; do
  if [ $kind = gui ]; then DEF=""; SUB=-mwindows; NAME=ZipDeck; DESC="ZipDeck"; OUT="$STAGE/ZipDeck.exe"
  else DEF=-DCLI; SUB=-mconsole; NAME=zipdeck; DESC="ZipDeck command line"; OUT="$STAGE/bin/zipdeck.exe"; fi
  sed -e "s/@VER_COMMA@/$VER_COMMA/g" -e "s/@VER@/$VERSION/g" -e "s/@AUTHOR@/$AUTHOR/g" -e "s/@NAME@/$NAME/g" -e "s/@DESC@/$DESC/g" \
      windows/launcher.rc.in > "$WORK/obj/$kind.rc"
  cp windows/launcher.manifest "$WORK/obj/"
  mkdir -p "$WORK/obj/assets"; cp assets/zipdeck.ico "$WORK/obj/assets/"
  sed -i 's#\.\./assets#assets#' "$WORK/obj/$kind.rc"
  (cd "$WORK/obj" && $M-windres $kind.rc -O coff -o $kind.res.o)
  $M-gcc -O2 -Wall -s -static $DEF $SUB -Iwindows -o "$OUT" windows/launcher.c "$WORK/obj/$kind.res.o"
done

echo "== staging app"
cp zipdeck.py zipdeck_gui.py zd_bootstrap.py "$STAGE/app/"
cp assets/zipdeck.png assets/zipdeck.ico "$STAGE/app/assets/"
cp windows/README.txt "$STAGE/README.txt"

echo "== checking dependencies"
python3 windows/check_bundle.py "$STAGE"

echo "== building installer"
mkdir -p dist-installer
SIGFLAG=""; [ "$REQUIRE_SIGNATURE" = 1 ] && SIGFLAG="-DREQUIRE_SIGNATURE=1"
echo "   signature required to run: $REQUIRE_SIGNATURE"
makensis -V2 $SIGFLAG -DVERSION="$VERSION" -DAUTHOR="$AUTHOR" -DSTAGE="$STAGE" -DROOT="$ROOT" -DOUTFILE="$ROOT/dist-installer/ZipDeck-Setup.exe" windows/zipdeck.nsi
ls -l dist-installer/ZipDeck-Setup.exe
