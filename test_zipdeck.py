"""Tests for ZipDeck. Run: python -m unittest -v

The disk-space tests emulate a small disk: free space is (limit - bytes used under
the work folder), and every fsync records the peak usage, so the tests prove the
extraction never needed more than the emulated disk held.
"""
import os
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from unittest import mock

import zipdeck


class Crash(BaseException):
    """Stands in for a power cut / kill -9."""


def used_bytes(root):
    total = 0
    for base, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


def read(path):
    with open(path, "rb") as f:
        return f.read()


def make_zip(path, files, compression=zipfile.ZIP_STORED):
    with zipfile.ZipFile(path, "w", compression) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def tree(root):
    out = {}
    for base, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(base, name)
            with open(full, "rb") as f:
                out[os.path.relpath(full, root).replace(os.sep, "/")] = f.read()
    return out


def sample_files():
    return {
        "readme.txt": b"hello\n" * 50,
        "data/a.bin": os.urandom(30_000),
        "data/b.bin": os.urandom(45_000),
        "data/deep/c.txt": b"compressible " * 3000,
        "data/deep/empty.txt": b"",
        "d.bin": os.urandom(20_000),
        "empty-dir/": b"",
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)
        env = mock.patch.dict(os.environ, {"ZIPDECK_HOME": os.path.join(self.tmp.name, "home")})
        env.start()
        self.addCleanup(env.stop)
        self.archive = os.path.join(self.work, "game.zip")
        self.out = os.path.join(self.work, "game")

    def extract(self, **kw):
        kw.setdefault("assume_yes", True)
        kw.setdefault("quiet", True)
        kw.setdefault("keep_free", 0)
        return zipdeck.extract_archive(self.archive, **kw)

    def assertExtracted(self, files):
        expected = {k: v for k, v in files.items() if not k.endswith("/")}
        self.assertEqual(tree(self.out), expected)
        for k in files:
            if k.endswith("/"):
                self.assertTrue(os.path.isdir(os.path.join(self.out, k)))


class Extraction(Base):
    def test_in_place_matches_original_and_consumes_archive(self):
        files = sample_files()
        make_zip(self.archive, files, zipfile.ZIP_DEFLATED)
        self.extract(max_batch_files=2)
        self.assertExtracted(files)
        self.assertFalse(os.path.exists(self.archive))
        self.assertFalse(os.path.exists(zipdeck.state_path(self.archive)))

    def test_keep_archive_leaves_archive_untouched(self):
        files = sample_files()
        make_zip(self.archive, files, zipfile.ZIP_DEFLATED)
        before = read(self.archive)
        self.extract(keep_archive=True)
        self.assertExtracted(files)
        self.assertEqual(read(self.archive), before)

    def test_all_compression_methods(self):
        files = {"a.txt": b"abc" * 5000, "b.bin": os.urandom(10_000)}
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            with self.subTest(method=method):
                if os.path.exists(self.out):
                    import shutil
                    shutil.rmtree(self.out)
                make_zip(self.archive, files, method)
                self.extract()
                self.assertExtracted(files)

    def test_existing_files_are_not_overwritten_by_default(self):
        files = {"a.txt": b"new"}
        make_zip(self.archive, files)
        os.makedirs(self.out)
        with open(os.path.join(self.out, "a.txt"), "wb") as f:
            f.write(b"mine")
        with self.assertRaises(zipdeck.ZipDeckError) as cm:
            self.extract()
        self.assertEqual(cm.exception.code, zipdeck.EXIT_FAIL)
        self.assertTrue(os.path.exists(self.archive))
        self.assertEqual(read(os.path.join(self.out, "a.txt")), b"mine")
        self.extract(overwrite=True)
        self.assertEqual(read(os.path.join(self.out, "a.txt")), b"new")

    def test_zip64_sized_index_is_rebuilt(self):
        # Force the ZIP64 end record path of build_tail and let zipfile read it back.
        recs = []
        with zipfile.ZipFile(self.archive, "w") as zf:
            zf.writestr("x.txt", b"x")
        with zipfile.ZipFile(self.archive) as zf:
            with open(self.archive, "rb") as f:
                recs = zipdeck.read_cd_records(f, zf.start_dir, 1)
            data = read(self.archive)[:zf.start_dir]
        big = zipdeck.build_tail(recs * 70000, len(data))  # >= 0xFFFF entries
        self.assertIn(b"PK\x06\x06", big)  # zip64 end record present


class DiskSpace(Base):
    def test_fits_only_because_it_is_in_place(self):
        files = {f"f{i:02}.bin": os.urandom(1_000_000) for i in range(20)}
        make_zip(self.archive, files)  # stored: archive ~ 20 MB, output 20 MB
        limit = os.path.getsize(self.archive) + 6_000_000
        peak = [0]
        real_fsync = os.fsync

        def spy(fd):
            peak[0] = max(peak[0], used_bytes(self.work))
            real_fsync(fd)

        with ExitStack() as st:
            st.enter_context(mock.patch.object(zipdeck, "free_space",
                                               lambda _p: limit - used_bytes(self.work)))
            st.enter_context(mock.patch("os.fsync", spy))
            with self.assertRaises(zipdeck.ZipDeckError) as cm:
                self.extract(keep_archive=True)  # a normal extraction needs 2x
            self.assertEqual(cm.exception.code, zipdeck.EXIT_SPACE)
            self.extract()  # in place fits
        self.assertExtracted(files)
        self.assertLessEqual(peak[0], limit)
        self.assertFalse(os.path.exists(self.archive))

    def test_too_big_is_refused_before_anything_changes(self):
        files = {"big.bin": os.urandom(2_000_000)}
        make_zip(self.archive, files)
        before = read(self.archive)
        limit = os.path.getsize(self.archive) + 500_000
        with mock.patch.object(zipdeck, "free_space", lambda _p: limit - used_bytes(self.work)):
            with self.assertRaises(zipdeck.ZipDeckError) as cm:
                self.extract()
        self.assertEqual(cm.exception.code, zipdeck.EXIT_SPACE)
        self.assertEqual(read(self.archive), before)
        self.assertFalse(os.path.exists(zipdeck.state_path(self.archive)))
        self.assertFalse(os.path.exists(self.out))


class CrashSafety(Base):
    def run_with_crash_at(self, n):
        calls = [0]
        real = os.fsync

        def fsync(fd):
            calls[0] += 1
            if calls[0] == n:
                raise Crash()
            real(fd)

        with mock.patch("os.fsync", fsync):
            self.extract(max_batch_files=2)
        return calls[0]

    def test_crash_at_every_fsync_then_resume(self):
        files = sample_files()
        make_zip(self.archive, files, zipfile.ZIP_DEFLATED)
        pristine = read(self.archive)

        counted = [0]
        real = os.fsync

        def counting(fd):
            counted[0] += 1
            real(fd)

        with mock.patch("os.fsync", counting):
            self.extract(max_batch_files=2)
        total = counted[0]
        self.assertGreater(total, 10)

        for n in range(1, total + 1):
            with self.subTest(crash_at=n):
                import shutil
                shutil.rmtree(self.out, ignore_errors=True)
                for p in (self.archive, zipdeck.state_path(self.archive)):
                    if os.path.exists(p):
                        os.remove(p)
                with open(self.archive, "wb") as f:
                    f.write(pristine)
                with self.assertRaises(Crash):
                    self.run_with_crash_at(n)
                if os.path.exists(self.archive) or os.path.exists(zipdeck.state_path(self.archive)):
                    self.extract(max_batch_files=2)  # same command again = resume
                self.assertExtracted(files)
                self.assertFalse(os.path.exists(self.archive))
                self.assertFalse(os.path.exists(zipdeck.state_path(self.archive)))

    def test_restore_after_interruption_gives_valid_zip(self):
        files = sample_files()
        make_zip(self.archive, files, zipfile.ZIP_DEFLATED)
        # crash after a few batches
        with self.assertRaises(Crash):
            self.run_with_crash_at(9)
        self.assertTrue(os.path.exists(zipdeck.state_path(self.archive)))
        zipdeck.restore_archive(self.archive, quiet=True)
        self.assertFalse(os.path.exists(zipdeck.state_path(self.archive)))
        with zipfile.ZipFile(self.archive) as zf:
            self.assertIsNone(zf.testzip())
            left = {i.filename for i in zf.infolist()}
        done = set(tree(self.out))
        expect_files = {k for k in files if not k.endswith("/")}
        self.assertEqual({n for n in left if not n.endswith("/")} | done, expect_files)
        for name in done:
            self.assertEqual(tree(self.out)[name], files[name])


class Hostile(Base):
    def test_path_traversal_is_refused_untouched(self):
        make_zip(self.archive, {"ok.txt": b"fine", "../evil.txt": b"bad"})
        before = read(self.archive)
        with self.assertRaises(zipdeck.ZipDeckError) as cm:
            self.extract()
        self.assertEqual(cm.exception.code, zipdeck.EXIT_DAMAGED)
        self.assertEqual(read(self.archive), before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "work", "evil.txt")))
        self.assertFalse(os.path.exists(zipdeck.state_path(self.archive)))

    def test_absolute_and_duplicate_names_are_refused(self):
        make_zip(self.archive, {"/etc/passwd": b"x"})
        with self.assertRaises(zipdeck.ZipDeckError):
            self.extract()
        with zipfile.ZipFile(self.archive, "w") as zf:
            with self.assertWarns(UserWarning):
                zf.writestr("a.txt", b"1")
                zf.writestr("a.txt", b"2")
        with self.assertRaises(zipdeck.ZipDeckError) as cm:
            self.extract()
        self.assertEqual(cm.exception.code, zipdeck.EXIT_DAMAGED)

    def test_progress_file_from_someone_else_is_not_followed(self):
        make_zip(self.archive, {"a.txt": b"x" * 100})
        with self.assertRaises(Crash):
            calls = [0]
            real = os.fsync

            def fsync(fd):
                calls[0] += 1
                if calls[0] == 4:
                    raise Crash()
                real(fd)

            with mock.patch("os.fsync", fsync):
                self.extract()
        # a different user (different key) cannot make ZipDeck follow the progress file
        with mock.patch.dict(os.environ, {"ZIPDECK_HOME": os.path.join(self.tmp.name, "other")}):
            with self.assertRaises(zipdeck.ZipDeckError) as cm:
                self.extract()
        self.assertEqual(cm.exception.code, zipdeck.EXIT_DAMAGED)


class Damage(Base):
    def test_bad_checksum_stops_before_deleting_that_file(self):
        files = {f"f{i}.bin": os.urandom(5000) for i in range(6)}
        make_zip(self.archive, files)
        with zipfile.ZipFile(self.archive) as zf:
            victim = zf.getinfo("f2.bin")
            pos = victim.header_offset + 30 + len(victim.filename) + 100
        data = bytearray(read(self.archive))
        data[pos] ^= 0xFF
        with open(self.archive, "wb") as f:
            f.write(bytes(data))

        with self.assertRaises(zipdeck.ZipDeckError) as cm:
            self.extract(max_batch_files=1)
        self.assertEqual(cm.exception.code, zipdeck.EXIT_DAMAGED)
        # f3..f5 were extracted; f2 (damaged) and f0, f1 are still in the archive
        self.assertEqual(set(tree(self.out)), {"f3.bin", "f4.bin", "f5.bin"})
        zipdeck.restore_archive(self.archive, quiet=True)
        with zipfile.ZipFile(self.archive) as zf:
            self.assertEqual({i.filename for i in zf.infolist()}, {"f0.bin", "f1.bin", "f2.bin"})
            self.assertEqual(zf.testzip(), "f2.bin")


if __name__ == "__main__":
    unittest.main()
