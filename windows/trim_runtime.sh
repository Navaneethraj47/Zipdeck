#!/bin/sh
# Remove what the app does not need (tests, docs, headers, import libraries, package metadata).
R="$1"
cd "$R" || exit 1
rm -rf conda-meta Tools Scripts include libs Menu \
  Lib/test Lib/idlelib Lib/ensurepip Lib/lib2to3 Lib/turtledemo Lib/site-packages \
  Lib/tkinter/test Lib/unittest/test \
  Library/include Library/share Library/man Library/lib/cmake Library/lib/pkgconfig \
  Library/lib/tk8.6/demos Library/lib/itcl* Library/lib/thread* Library/lib/sqlite3* \
  Library/lib/tdbc* Library/lib/Tix* Library/lib/nmake* 2>/dev/null
find . -name "*.lib" -delete
find . -name "*.pdb" -delete
find . -name "*.a" -delete
rm -f DLLs/_msi.pyd vcamp140.dll Library/bin/vcamp140.dll DLLs/_test*.pyd DLLs/xx*.pyd DLLs/_ctypes_test.pyd DLLs/_sqlite3.pyd DLLs/_tkinter.pdb
rm -f Library/bin/sqlite3.dll Library/bin/libsqlite3.dll Library/bin/sqlite3*.dll 2>/dev/null
mkdir -p Lib/site-packages
exit 0
