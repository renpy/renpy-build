"""Tests of the decisions about prebuilt Python archives, run without a remote service or a build tree."""

from __future__ import annotations

import re
import argparse
import dataclasses
import hashlib
import http.server
import os
import tarfile
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from unittest.mock import patch

import urllib3.exceptions

from renpybuild import prebuilt
from renpybuild.context import Context
from renpybuild.prebuilt import PrebuiltError
from tasks.python3 import install_files

BODY = b"the archive " * 1000
BODY_SHA256 = hashlib.sha256(BODY).hexdigest()
OTHER_SHA256 = hashlib.sha256(b"something else").hexdigest()

RECORD = prebuilt.Archive("linux-x86_64", "https://example.invalid/a.tar.gz", "a-1.tar.gz", BODY_SHA256, "3.15.3")


def serve(*chunks: bytes) -> Callable[[str, tuple[int, int]], Iterator[bytes]]:
    """Returns a stand-in for the network that replies with `chunks`."""

    def open_url(url: str, timeout: tuple[int, int]) -> Iterator[bytes]:
        yield from chunks

    return open_url


def refuse(url: str, timeout: tuple[int, int]) -> Iterator[bytes]:
    """A stand-in for the network that must not be reached."""

    raise AssertionError("The network was used.")


class DirectoryTestCase(unittest.TestCase):
    """Gives each test an empty scratch directory."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.dest = self.directory / "tars" / "a-1.tar.gz"

    def list_files(self) -> list[str]:
        """Returns the files under the scratch directory, as sorted relative paths."""

        return sorted(str(i.relative_to(self.directory)) for i in self.directory.rglob("*") if i.is_file())


class FetchTests(DirectoryTestCase):
    """Downloading: what ends up in the cache, and what each failure leaves behind."""

    def test_download_is_stored_once_verified(self) -> None:
        prebuilt.fetch("u", self.dest, BODY_SHA256, open_url=serve(BODY[:100], BODY[100:]))

        self.assertEqual(self.dest.read_bytes(), BODY)
        self.assertEqual(self.list_files(), ["tars/a-1.tar.gz"])

    def test_wrong_content_is_rejected_and_not_kept(self) -> None:
        """A truncated or tampered download must not become the cached file, nor leave its partial file."""

        with self.assertRaisesRegex(PrebuiltError, BODY_SHA256):
            prebuilt.fetch("u", self.dest, BODY_SHA256, open_url=serve(BODY[:-1]))

        self.assertEqual(self.list_files(), [])

    def test_matching_cached_file_is_not_downloaded_again(self) -> None:
        self.dest.parent.mkdir()
        self.dest.write_bytes(BODY)

        prebuilt.fetch("u", self.dest, BODY_SHA256, open_url=refuse)

        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_wrong_cached_file_is_reported_and_left_alone(self) -> None:
        """A cached file may be one the user placed, so a wrong one stops the build but is neither replaced nor deleted."""

        self.dest.parent.mkdir()
        self.dest.write_bytes(b"stale")

        with self.assertRaisesRegex(PrebuiltError, str(self.dest)):
            prebuilt.fetch("u", self.dest, BODY_SHA256, open_url=refuse)

        self.assertEqual(self.dest.read_bytes(), b"stale")

    def test_error_reply_names_the_url_and_the_manual_path(self) -> None:
        """Covers HTTP errors, refused connections and timeouts, all of which requests raises as OSError."""

        def open_url(url: str, timeout: tuple[int, int]) -> Iterator[bytes]:
            raise TimeoutError("read timed out")
            yield b""  # Makes this a generator, like the real function.

        with self.assertRaises(PrebuiltError) as caught:
            prebuilt.fetch("https://example.invalid/a", self.dest, BODY_SHA256, open_url=open_url)

        message = str(caught.exception)
        self.assertIn("https://example.invalid/a", message)
        self.assertIn("read timed out", message)
        self.assertIn(str(self.dest), message)
        self.assertEqual(self.list_files(), [])

    def test_connection_lost_midway_leaves_nothing(self) -> None:
        def open_url(url: str, timeout: tuple[int, int]) -> Iterator[bytes]:
            yield BODY[:100]
            raise ConnectionError("reset")

        with self.assertRaisesRegex(PrebuiltError, "reset"):
            prebuilt.fetch("u", self.dest, BODY_SHA256, open_url=open_url)

        self.assertEqual(self.list_files(), [])

    def test_trickling_download_stops_at_the_deadline(self) -> None:
        """Each read arrives in time, but the whole download takes too long; the clock advances 10 s per call."""

        now = [0.0]

        def clock() -> float:
            now[0] += 10.0
            return now[0]

        with self.assertRaisesRegex(PrebuiltError, "longer than 25 seconds"):
            prebuilt.fetch("u", self.dest, None, open_url=serve(b"a", b"b", b"c", b"d"), deadline=25, clock=clock)

        self.assertEqual(self.list_files(), [])

    def test_download_within_the_deadline_succeeds(self) -> None:
        now = [0.0]

        def clock() -> float:
            now[0] += 10.0
            return now[0]

        prebuilt.fetch("u", self.dest, None, open_url=serve(b"a", b"b"), deadline=25, clock=clock)

        self.assertEqual(self.dest.read_bytes(), b"ab")

    def test_interrupted_download_is_overwritten_by_the_next(self) -> None:
        """An interrupted run leaves only the partial file, which the next run must not append to or trust."""

        self.dest.parent.mkdir()
        self.dest.with_name("a-1.tar.gz.tmp").write_bytes(b"left over from a killed build")

        prebuilt.fetch("u", self.dest, BODY_SHA256, open_url=serve(BODY))

        self.assertEqual(self.dest.read_bytes(), BODY)
        self.assertEqual(self.list_files(), ["tars/a-1.tar.gz"])


class SlowHandler(http.server.BaseHTTPRequestHandler):
    """
    Serves BODY at /ok and 404 elsewhere. At /slow it promises BODY but sends a byte every 20 ms for three seconds
    and then closes the connection, so a download that waits for it fails instead of hanging the tests. At /stall
    it sends the headers and one byte at once, then nothing for two seconds.
    """

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path not in ("/ok", "/slow", "/stall"):
            self.send_error(404)
            return

        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()

        if self.path == "/ok":
            self.wfile.write(BODY)
            return

        if self.path == "/stall":
            self.wfile.write(BODY[:1])
            self.wfile.flush()
            time.sleep(2)
            return

        try:
            for i in range(150):
                self.wfile.write(BODY[i : i + 1])
                self.wfile.flush()
                time.sleep(0.02)
        except OSError:
            # The client gave up, which is what the test expects.
            pass


class RealDownloadTests(DirectoryTestCase):
    """
    The real downloader, open_with_requests, against a server on the loopback interface. The other download tests
    replace it, so they can't show how it reads a body or which errors it raises.
    """

    def setUp(self) -> None:
        super().setUp()

        # requests would otherwise send these requests to a proxy named in the environment.
        environment = patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        environment.start()
        self.addCleanup(environment.stop)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        self.server.daemon_threads = True
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()

        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def test_body_is_downloaded(self) -> None:
        prebuilt.fetch(self.url + "/ok", self.dest, BODY_SHA256)

        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_http_error_is_reported(self) -> None:
        with self.assertRaisesRegex(PrebuiltError, "404 Client Error"):
            prebuilt.fetch(self.url + "/missing", self.dest, BODY_SHA256)

        self.assertEqual(self.list_files(), [])

    def test_trickling_server_is_stopped_by_the_deadline(self) -> None:
        """
        The server sends a byte every 20 ms, always inside the read timeout. The download has to stop at its
        half-second deadline, not wait for a full chunk or for the server to close the connection.
        """

        started = time.monotonic()

        with self.assertRaisesRegex(PrebuiltError, "longer than"):
            prebuilt.fetch(self.url + "/slow", self.dest, BODY_SHA256, deadline=0.5)

        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.list_files(), [])

    def test_stalled_server_is_reported(self) -> None:
        """
        A read timeout while the body is being read comes from urllib3, below requests, and still has to end as a
        PrebuiltError. The headers arrive at once and the 0.3 s timeout is generous, so that the timeout happens
        in the body even on a loaded machine; the error's chain of causes shows that it did.
        """

        with self.assertRaisesRegex(PrebuiltError, "timed out") as caught:
            prebuilt.fetch(self.url + "/stall", self.dest, BODY_SHA256, timeout=(5, 0.3))

        causes = []
        cause = caught.exception.__cause__

        while cause is not None:
            causes.append(type(cause))
            cause = cause.__cause__

        self.assertIn(urllib3.exceptions.ReadTimeoutError, causes)
        self.assertEqual(self.list_files(), [])


class StampTests(unittest.TestCase):
    """Deciding whether what was unpacked is still what the build calls for."""

    def test_current_stamp_needs_no_unpack(self) -> None:
        stamp = prebuilt.stamp_for(RECORD, ["zlib", "math"])

        self.assertFalse(prebuilt.needs_unpack(stamp, RECORD, ["math", "zlib"]))

    def test_missing_stamp_needs_unpack(self) -> None:
        self.assertTrue(prebuilt.needs_unpack(None, RECORD, ["zlib"]))

    def test_each_change_needs_unpack(self) -> None:
        stamp = prebuilt.stamp_for(RECORD, ["zlib"])

        changes = {
            "digest": (dataclasses.replace(RECORD, sha256=OTHER_SHA256), ["zlib"]),
            "file": (dataclasses.replace(RECORD, filename="a-2.tar.gz"), ["zlib"]),
            "version": (dataclasses.replace(RECORD, python_version="3.15.4"), ["zlib"]),
            "selection": (RECORD, ["zlib", "math"]),
        }

        for name, (record, wanted) in changes.items():
            with self.subTest(name):
                self.assertTrue(prebuilt.needs_unpack(stamp, record, wanted))

    def test_read_stamp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stamp"
            self.assertIsNone(prebuilt.read_stamp(path))

            path.write_text("text\n")
            self.assertEqual(prebuilt.read_stamp(path), "text\n")


class VersionTests(unittest.TestCase):
    """All platforms share one standard library, so all archives must be one version."""

    def test_pinned_archives_agree(self) -> None:
        prebuilt.check_versions(prebuilt.ARCHIVES.values())

    def test_mismatch_names_the_target(self) -> None:
        odd = dataclasses.replace(RECORD, target="mac-arm64", python_version="3.15.2")

        with self.assertRaisesRegex(PrebuiltError, r"mac-arm64 \(3\.15\.2\)"):
            prebuilt.check_versions([RECORD, odd], "3.15.3")

    def test_pinned_file_names_carry_the_version(self) -> None:
        """A new pin must get a new cache file name, or the old cached file would be reported as wrong."""

        for record in prebuilt.ARCHIVES.values():
            with self.subTest(record.target):
                self.assertIn(record.python_version, record.filename)


class MigrationTests(unittest.TestCase):
    """Which platforms may be built, and which libraries are still compiled for a target."""

    def test_migrated_and_host_platforms_pass(self) -> None:
        prebuilt.require_migrated("linux", {"linux"})
        prebuilt.require_migrated("host", {"linux"})

    def test_other_platform_is_refused_with_its_phase(self) -> None:
        with self.assertRaisesRegex(PrebuiltError, "web.*a later phase.*Build only: linux"):
            prebuilt.require_migrated("web", {"linux"})

    def test_libraries_built_per_target(self) -> None:
        cases = [
            ("zlib", "linux", "x86_64", True),
            ("zlib", "windows", "x86_64", True),
            ("zlib", "mac", "arm64", False),
            ("zlib", "android", "arm64_v8a", False),
            # Android has a zlib of its own, which the Python built from source uses too.
            ("zlib", "android", "armeabi_v7a", False),
            ("zlib", "web", "wasm", True),
            ("libffi", "android", "armeabi_v7a", True),
            ("openssl", "linux", "x86_64", False),
            ("openssl", "android", "armeabi_v7a", True),
            ("openssl", "android", "x86_64", False),
            ("bzip2", "web", "wasm", True),
            ("xz", "windows", "x86_64", False),
            ("libffi", "ios", "arm64", True),
            ("libffi", "mac", "x86_64", False),
            ("libffi", "android", "armeabi_v7a", True),
        ]

        for library, platform, arch, expected in cases:
            with self.subTest(f"{library} {platform}-{arch}"):
                self.assertEqual(prebuilt.builds_library(library, platform, arch), expected)

    def test_obsolete_library_files_follow_what_is_built(self) -> None:
        """Only what a target has stopped building is removed; a library it still builds must stay."""

        mac = prebuilt.obsolete_library_files("mac", "arm64")
        self.assertIn("lib/libz.a", mac)
        self.assertIn("include/zlib.h", mac)
        self.assertIn("lib/libffi.a", mac)
        self.assertIn("include/openssl", mac)

        linux = prebuilt.obsolete_library_files("linux", "x86_64")
        self.assertIn("lib/libssl.a", linux)
        self.assertNotIn("lib/libz.a", linux)
        self.assertNotIn("include/zlib.h", linux)

        ios = prebuilt.obsolete_library_files("ios", "arm64", migrated={"ios"})
        self.assertNotIn("lib/libffi.a", ios)
        self.assertIn("lib/libz.a", ios)

        # The ABI whose Python is built from source keeps everything but zlib, which Android supplies.
        self.assertEqual(
            prebuilt.obsolete_library_files("android", "armeabi_v7a", migrated={"android"}),
            sorted(prebuilt.LIBRARY_FILES["zlib"]),
        )
        self.assertEqual(prebuilt.obsolete_library_files("web", "wasm", migrated={"web"}), [])

    def test_nothing_is_obsolete_before_a_platform_is_migrated(self) -> None:
        """A platform still on its old build keeps every library that build installed."""

        self.assertEqual(prebuilt.obsolete_library_files("ios", "arm64", migrated={"linux"}), [])
        self.assertNotEqual(prebuilt.obsolete_library_files("ios", "arm64", migrated={"ios"}), [])

    def test_dependents_are_rebuilt_when_their_library_is_removed(self) -> None:
        """Removing a library reruns, for that target only, the tasks of the modules configured against it."""

        markers = [
            "build-freetype.mac-arm64",
            "unpack-freetype.mac-arm64",
            "build-libpng.mac-arm64",
            "build-libpng.mac-x86_64",
            "build-fribidi.mac-arm64",
            "build-freetype.linux-x86_64",
            "build-libpng.linux-x86_64",
        ]

        # zlib leaves macOS: everything configured against it runs again, but only for this target.
        self.assertEqual(
            prebuilt.dependents_to_rebuild("mac", "arm64", ["lib/libz.a"], markers),
            ["build-freetype.mac-arm64", "build-libpng.mac-arm64", "unpack-freetype.mac-arm64"],
        )

        # Linux keeps zlib, so only bzip2's dependents run again there.
        self.assertEqual(
            prebuilt.dependents_to_rebuild("linux", "x86_64", ["lib/libbz2.a", "lib/libz.a"], markers),
            ["build-freetype.linux-x86_64"],
        )

        # A library without dependents, such as OpenSSL, reruns nothing.
        self.assertEqual(prebuilt.dependents_to_rebuild("mac", "arm64", ["lib/libssl.a"], markers), [])

    def test_dependents_are_left_alone_once_the_library_is_gone(self) -> None:
        """Nothing is rebuilt on later builds, or on a platform that still uses its old build."""

        markers = ["build-freetype.mac-arm64", "build-libpng.mac-arm64", "build-libpng.ios-arm64"]

        self.assertEqual(prebuilt.dependents_to_rebuild("mac", "arm64", [], markers), [])
        self.assertEqual(prebuilt.dependents_to_rebuild("ios", "arm64", ["lib/libz.a"], markers, migrated={"mac"}), [])

    def test_every_target_has_a_layout(self) -> None:
        """Each target with a list of wanted extensions has a layout, and an archive unless it is built from source."""

        for target in prebuilt.WANTED_EXTENSIONS:
            platform, arch = target.split("-", 1)

            with self.subTest(target):
                self.assertEqual(target not in prebuilt.ARCHIVES, prebuilt.builds_python_from_source(platform, arch))
                self.assertIsInstance(prebuilt.layout_for(platform, arch), prebuilt.Layout)

                if platform == "mac":
                    self.assertIn(arch, prebuilt.MAC_MIN_OS)

    def test_layout_of_a_single_target_takes_precedence(self) -> None:
        """The Android ABI built from source ships no separate OpenSSL; the prebuilt ABIs do."""

        prebuilt_abi = prebuilt.layout_for("android", "arm64_v8a")
        source_abi = prebuilt.layout_for("android", "armeabi_v7a")

        self.assertIn("lib/libssl_python.so", prebuilt_abi.libraries)
        self.assertEqual(source_abi.libraries, ("lib/libpython3.15.so",))
        self.assertIs(prebuilt.layout_for("linux", "aarch64"), prebuilt.LAYOUTS["linux"])

    def test_unknown_library_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            prebuilt.builds_library("zlibb", "linux", "x86_64")


class InvalidationTests(DirectoryTestCase):
    """What a changed Python makes out of date."""

    def test_only_python_dependent_tasks_of_the_target(self) -> None:
        markers = [
            "build-pyobjus.mac-arm64",
            "build-pyobjus.mac-x86_64",
            "build-zlib.mac-arm64",
            "build-libpng.android-armeabi_v7a",
            "unpack-pyobjus.mac-arm64",
        ]

        self.assertEqual(prebuilt.markers_to_invalidate("mac-arm64", markers), ["build-pyobjus.mac-arm64"])
        self.assertEqual(prebuilt.markers_to_invalidate("android-armeabi_v7a", markers), [])
        self.assertEqual(prebuilt.markers_to_invalidate("linux-x86_64", markers), [])

    def test_swap_replaces_the_whole_directory(self) -> None:
        """No file of the old directory may survive, and the leftover of an earlier interrupted swap is cleared."""

        final = self.directory / "python3.15"
        new = self.directory / "python3.15.new"
        old = self.directory / "python3.15.old"

        for directory, name in [(final, "removed.pyc"), (new, "added.pyc"), (old, "ancient.pyc")]:
            directory.mkdir()
            (directory / name).write_text(name)

        prebuilt.swap_directory(new, final)

        self.assertEqual(self.list_files(), ["python3.15/added.pyc"])
        self.assertFalse(new.exists() or old.exists())

    def test_swap_creates_a_missing_directory(self) -> None:
        """After a crash between the two renames there is no final directory; the next build must recreate it."""

        new = self.directory / "python3.15.new"
        new.mkdir()
        (new / "added.pyc").write_text("")

        prebuilt.swap_directory(new, self.directory / "python3.15")

        self.assertEqual(self.list_files(), ["python3.15/added.pyc"])


class UnpackTests(DirectoryTestCase):
    """Context.unpack_prebuilt, driven in a scratch build tree with a small local archive and no network."""

    def setUp(self) -> None:
        super().setUp()

        # Context honors RENPY_BUILD_TMP; without this, a developer's setting would move the build tree out of
        # the scratch directory.
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("RENPY_BUILD_TMP", None)

        self.context = Context("linux", "x86_64", self.directory, argparse.Namespace())
        self.context.set_names("arch", "prebuilt", "python3")
        self.unpacked = self.directory / "tmp" / "prebuilt" / "linux-x86_64"
        self.changes = 0

        self.pin("a-1.tar.gz", {"python/lib/one.so": "1", "python/include/Python.h": "h"})

    def pin(self, filename: str, members: dict[str, str], sha256: str | None = None) -> None:
        """Writes an archive holding `members` to the download cache and makes it the pinned linux-x86_64 one."""

        source = self.directory / "source" / filename
        archive = self.directory / "tmp" / "tars" / filename
        archive.parent.mkdir(parents=True, exist_ok=True)

        with tarfile.open(archive, "w:gz") as tar:
            for name, text in members.items():
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                tar.add(path, name)

        record = prebuilt.Archive(
            "linux-x86_64",
            "https://example.invalid/" + filename,
            filename,
            sha256 or prebuilt.hash_file(archive),
            prebuilt.PYTHON_VERSION,
        )

        patcher = patch.dict(prebuilt.ARCHIVES, {"linux-x86_64": record})
        patcher.start()
        self.addCleanup(patcher.stop)

    def unpack(self, wanted: tuple[str, ...] = ("one",)) -> bool:
        return self.context.unpack_prebuilt("linux-x86_64", self.unpacked, wanted, on_change=self.count_change)

    def count_change(self) -> None:
        self.changes += 1

    def list_unpacked(self) -> list[str]:
        return sorted(str(i.relative_to(self.unpacked)) for i in self.unpacked.rglob("*") if i.is_file())

    def test_unpacks_once(self) -> None:
        self.assertTrue(self.unpack())
        self.assertEqual(
            self.list_unpacked(), ["python-prebuilt.stamp", "python/include/Python.h", "python/lib/one.so"]
        )

        self.assertFalse(self.unpack())
        self.assertEqual(self.changes, 1)

    def test_new_pin_replaces_everything(self) -> None:
        """No file of the previous Python may remain, and what was built from it is invalidated again."""

        self.unpack()
        self.pin("a-2.tar.gz", {"python/lib/two.so": "2"})

        self.assertTrue(self.unpack())
        self.assertEqual(self.list_unpacked(), ["python-prebuilt.stamp", "python/lib/two.so"])
        self.assertEqual(self.changes, 2)

    def test_new_selection_unpacks_again(self) -> None:
        self.unpack()

        self.assertTrue(self.unpack(("one", "two")))
        self.assertEqual(self.changes, 2)

    def test_interrupted_unpack_is_redone(self) -> None:
        """A failure after the files are unpacked, but before the unpack is recorded, must not look complete."""

        def interrupt() -> None:
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.context.unpack_prebuilt("linux-x86_64", self.unpacked, ("one",), on_change=interrupt)

        self.assertTrue(self.unpack())
        self.assertEqual(self.changes, 1)

    def test_interrupted_replacement_does_not_keep_the_old_stamp(self) -> None:
        """While a new pin replaces an old one, going back to the old pin must not find its stamp still valid."""

        self.unpack()
        first = prebuilt.ARCHIVES["linux-x86_64"]
        self.pin("a-2.tar.gz", {"python/lib/two.so": "2"})

        def interrupt() -> None:
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.context.unpack_prebuilt("linux-x86_64", self.unpacked, ("one",), on_change=interrupt)

        with patch.dict(prebuilt.ARCHIVES, {"linux-x86_64": first}):
            self.assertTrue(self.unpack())

        self.assertEqual(self.list_unpacked(), ["python-prebuilt.stamp", "python/include/Python.h", "python/lib/one.so"])

    def test_wrong_archive_stops_before_anything_is_deleted(self) -> None:
        self.unpack()
        self.pin("a-2.tar.gz", {"python/lib/two.so": "2"}, sha256=OTHER_SHA256)

        with self.assertRaisesRegex(SystemExit, "a-2.tar.gz"):
            self.unpack()

        self.assertEqual(
            self.list_unpacked(), ["python-prebuilt.stamp", "python/include/Python.h", "python/lib/one.so"]
        )
        self.assertEqual(self.changes, 1)

    def test_version_mismatch_stops_the_build(self) -> None:
        odd = dataclasses.replace(prebuilt.ARCHIVES["linux-x86_64"], target="mac-arm64", python_version="3.14.0")

        with patch.dict(prebuilt.ARCHIVES, {"mac-arm64": odd}):
            with self.assertRaisesRegex(SystemExit, "mac-arm64"):
                self.unpack()

        self.assertFalse(self.unpacked.exists())


class InstallTests(DirectoryTestCase):
    """Installing Python's files beside Ren'Py's own."""

    def test_install_replaces_python_files_only(self) -> None:
        source = self.directory / "pydist"
        target = self.directory / "py3-linux-x86_64"
        source.mkdir()
        target.mkdir()

        (source / "libpython3.15.so.1.0").write_text("new")
        (source / "zlib.cpython-315-x86_64-linux-gnu.so").write_text("new")

        (target / "libpython3.15.so.1.0").write_text("old")
        mapped = open(target / "libpython3.15.so.1.0")
        self.addCleanup(mapped.close)
        (target / "_sqlite3.cpython-315-x86_64-linux-gnu.so").write_text("dropped from the selection")
        (target / "librenpython.so").write_text("Ren'Py's")

        install_files(target, {i.name: i for i in source.iterdir()})

        self.assertEqual(
            {i.name: i.read_text() for i in target.iterdir()},
            {
                "libpython3.15.so.1.0": "new",
                "zlib.cpython-315-x86_64-linux-gnu.so": "new",
                "librenpython.so": "Ren'Py's",
            },
        )

        # A process that has the old library open, as a running Ren'Py does, must keep seeing the old contents.
        self.assertEqual(mapped.read(), "old")


class ExtensionTests(unittest.TestCase):
    """Choosing the extension modules to ship, and the installed files to remove."""

    AVAILABLE = [
        "zlib.cpython-315-x86_64-linux-gnu.so",
        "math.cpython-315-x86_64-linux-gnu.so",
        "_sqlite3.cpython-315-x86_64-linux-gnu.so",
        "_testcapi.cpython-315-x86_64-linux-gnu.so",
        "README.txt",
    ]

    def test_names_of_extension_files(self) -> None:
        cases = {
            "zlib.cpython-315-x86_64-linux-gnu.so": "zlib",
            "_ctypes.cpython-315-darwin.so": "_ctypes",
            "_ssl.cpython-315-aarch64-linux-android.so": "_ssl",
            "math.cpython-315-iphoneos.so": "math",
            "_socket.pyd": "_socket",
            "libpython3.15.so.1.0": None,
            "libcrypto-3-x64.dll": None,
            "python315.dll": None,
            "empty.txt": None,
        }

        for filename, expected in cases.items():
            with self.subTest(filename):
                self.assertEqual(prebuilt.extension_name(filename), expected)

    def test_only_wanted_modules_are_selected(self) -> None:
        self.assertEqual(
            prebuilt.select_extensions(self.AVAILABLE, {"zlib", "math"}),
            ["math.cpython-315-x86_64-linux-gnu.so", "zlib.cpython-315-x86_64-linux-gnu.so"],
        )

    def test_missing_wanted_module_is_an_error(self) -> None:
        with self.assertRaisesRegex(PrebuiltError, "_lzma"):
            prebuilt.select_extensions(self.AVAILABLE, {"zlib", "_lzma"})

    def test_unshipped_modules_are_not_wanted(self) -> None:
        """Modules Ren'Py has never shipped, and test modules, must stay out of every target's selection."""

        for target, wanted in prebuilt.WANTED_EXTENSIONS.items():
            with self.subTest(target):
                self.assertFalse(wanted & {"_sqlite3", "_decimal", "_curses", "readline", "_tkinter", "_zstd", "_dbm"})
                self.assertFalse([i for i in wanted if i.startswith(("_test", "xx"))])

    def test_stale_python_files_are_removed_and_others_kept(self) -> None:
        existing = [
            "zlib.cpython-315-x86_64-linux-gnu.so",
            "_sqlite3.cpython-315-x86_64-linux-gnu.so",
            "old.cpython-312-x86_64-linux-gnu.so",
            "libpython3.12.so.1.0",
            "libpython3.15.so.1.0",
            "_socket.pyd",
            "python312.dll",
            "libcrypto-1_1-x64.dll",
            "libffi-7.dll",
            "vcruntime140.dll",
            "libpymod_zlib.so",
            "libssl_python.so",
            # Left by an install that was interrupted before its rename.
            "zlib.cpython-315-x86_64-linux-gnu.so.new",
            "librenpython.so.new",
            # Ren'Py's own files, which a Python install must never delete.
            "librenpython.so",
            "librenpython.dll",
            "libsteam_api.so",
            "libLive2DCubismCore.so",
            "renpy",
            "python",
            "pythonw.exe",
            "zsync",
            # Only a whole name counts, not one that merely starts like a Python file.
            "module.pyd.txt",
        ]

        wanted = ["zlib.cpython-315-x86_64-linux-gnu.so", "libpython3.15.so.1.0", "vcruntime140.dll"]

        self.assertEqual(
            prebuilt.stale_files(existing, wanted),
            sorted([
                "_sqlite3.cpython-315-x86_64-linux-gnu.so",
                "old.cpython-312-x86_64-linux-gnu.so",
                "libpython3.12.so.1.0",
                "_socket.pyd",
                "python312.dll",
                "libcrypto-1_1-x64.dll",
                "libffi-7.dll",
                "libpymod_zlib.so",
                "libssl_python.so",
                "zlib.cpython-315-x86_64-linux-gnu.so.new",
            ]),
        )


class AndroidTests(unittest.TestCase):
    """Android's module file names and the 16 KB page-size check."""

    def test_module_names_round_trip(self) -> None:
        for module in ["zlib", "_ssl", "xml_helper"]:
            with self.subTest(module):
                name = prebuilt.android_lib_name(module)
                self.assertRegex(name, r"^lib.+\.so$")
                self.assertEqual(prebuilt.android_module_name(name), module)

    def test_other_libraries_are_not_modules(self) -> None:
        for name in ["libpython3.15.so", "librenpython.so", "libpymod_.so", "libpymod_zlib.so.1"]:
            with self.subTest(name):
                self.assertIsNone(prebuilt.android_module_name(name))

    def test_source_build_is_redone_when_what_it_is_made_from_changes(self) -> None:
        """The compiled Python is current only for the same source, modules, build steps and static libraries."""

        record = prebuilt.ARCHIVES["source"]
        inputs = {"lib/libssl.a": "aa", "lib/libffi.a": "bb"}
        stamp = prebuilt.source_build_stamp(record, ["zlib", "_ssl"], 1, inputs)

        self.assertEqual(stamp, prebuilt.source_build_stamp(record, ["_ssl", "zlib"], 1, dict(reversed(inputs.items()))))
        self.assertTrue(stamp.startswith(prebuilt.stamp_for(record, ["zlib", "_ssl"])))

        self.assertNotEqual(stamp, prebuilt.source_build_stamp(record, ["zlib", "_ssl"], 2, inputs))
        self.assertNotEqual(stamp, prebuilt.source_build_stamp(record, ["zlib"], 1, inputs))
        self.assertNotEqual(
            stamp, prebuilt.source_build_stamp(record, ["zlib", "_ssl"], 1, {**inputs, "lib/libssl.a": "cc"})
        )
        self.assertNotEqual(
            stamp, prebuilt.source_build_stamp(prebuilt.ARCHIVES["linux-x86_64"], ["zlib", "_ssl"], 1, inputs)
        )

        # A stamp written by a plain unpack, or none at all, is never current.
        self.assertNotEqual(stamp, prebuilt.stamp_for(record, ["zlib", "_ssl"]))

    def test_install_names_rename_only_the_modules(self) -> None:
        """Extension modules get names Android extracts from an APK; libraries keep theirs."""

        names = prebuilt.android_install_names([
            "zlib.cpython-315-aarch64-linux-android.so",
            "_ssl.cpython-315-aarch64-linux-android.so",
            "libpython3.15.so",
            "libssl_python.so",
        ])

        self.assertEqual(
            names,
            {
                "zlib.cpython-315-aarch64-linux-android.so": "libpymod_zlib.so",
                "_ssl.cpython-315-aarch64-linux-android.so": "libpymod__ssl.so",
                "libpython3.15.so": "libpython3.15.so",
                "libssl_python.so": "libssl_python.so",
            },
        )

    def test_a_file_android_would_not_extract_is_refused(self) -> None:
        for name in ["cacert.pem", "python3.15.so", "libsqlite3.so.0"]:
            with self.subTest(name):
                with self.assertRaisesRegex(PrebuiltError, re.escape(name)):
                    prebuilt.android_install_names(["libpython3.15.so", name])

    def test_two_files_with_one_install_name_are_refused(self) -> None:
        """A library that already has a module's install name would be overwritten by that module."""

        with self.assertRaisesRegex(PrebuiltError, "libpymod_zlib.so"):
            prebuilt.android_install_names(["zlib.cpython-315-aarch64-linux-android.so", "libpymod_zlib.so"])

    def test_every_abi_ships_the_same_modules(self) -> None:
        """The ABI built from source must not fall behind the prebuilt ones, which share one standard library."""

        wanted = {prebuilt.WANTED_EXTENSIONS["android-" + arch] for arch in ("arm64_v8a", "x86_64", "armeabi_v7a")}
        self.assertEqual(len(wanted), 1)
        self.assertLessEqual({"_ssl", "_hashlib", "_ctypes", "zlib"}, set(wanted.pop()))

    READELF = """
Program Headers:
  Type           Offset   VirtAddr           PhysAddr           FileSiz  MemSiz   Flg Align
  PHDR           0x000040 0x0000000000000040 0x0000000000000040 0x000230 0x000230 R   0x8
  LOAD           0x000000 0x0000000000000000 0x0000000000000000 0x0a1c2c 0x0a1c2c R   {first}
  LOAD           0x0a4000 0x00000000000a4000 0x00000000000a4000 0x1d2f30 0x1d2f30 R E {second}
  GNU_STACK      0x000000 0x0000000000000000 0x0000000000000000 0x000000 0x000000 RW  0x0
"""

    def test_16k_alignment_passes(self) -> None:
        prebuilt.check_load_alignment(self.READELF.format(first="0x4000", second="0x10000"), 16384, "lib.so")

    def test_one_4k_segment_fails(self) -> None:
        with self.assertRaisesRegex(PrebuiltError, "lib.so.*4096"):
            prebuilt.check_load_alignment(self.READELF.format(first="0x4000", second="0x1000"), 16384, "lib.so")

    def test_unreadable_output_fails(self) -> None:
        """An empty or unparsed tool output must not count as a pass."""

        with self.assertRaisesRegex(PrebuiltError, "lib.so"):
            prebuilt.check_load_alignment("llvm-readelf: error: not an ELF file\n", 16384, "lib.so")


def list_ios_framework(modules: Iterable[str] = ("zlib", "_ssl")) -> list[str]:
    """Returns the file list of a small XCframework laid out like python.org's, with `modules` in every directory."""

    files = ["Info.plist", "build/utils.sh", "build/iOS-dylib-Info-template.plist", "lib/python3.15/os.py"]

    for directory, tag in (
        ("ios-arm64/lib-arm64", "iphoneos"),
        ("ios-arm64_x86_64-simulator/lib-arm64", "iphonesimulator"),
        ("ios-arm64_x86_64-simulator/lib-x86_64", "iphonesimulator"),
    ):
        files.append(f"{directory}/python3.15/_sysconfigdata__ios_{tag}.py")
        files.extend(f"{directory}/python3.15/lib-dynload/{i}.cpython-315-{tag}.so" for i in modules)
        files.append(f"{directory}/python3.15/lib-dynload/_ssl.xcprivacy")
        files.append(f"{directory}/python3.15/lib-dynload/_sqlite3.xcprivacy")

    for platform in ("ios-arm64", "ios-arm64_x86_64-simulator"):
        files.extend(f"{platform}/Python.framework/{i}" for i in ("Python", "Info.plist", "Headers/Python.h"))
        files.extend(f"{platform}/{i}" for i in ("bin/arm64-apple-ios-clang", "lib/libpython3.15.dylib"))

    return files


class IOSTests(unittest.TestCase):
    """What is kept of python.org's iOS XCframework."""

    def test_keeps_what_an_app_build_needs(self) -> None:
        kept = prebuilt.ios_framework_files(list_ios_framework(["zlib", "_ssl", "_sqlite3"]), {"zlib", "_ssl"})

        self.assertEqual(
            sorted(kept),
            sorted(
                ["Info.plist", "build/utils.sh", "build/iOS-dylib-Info-template.plist"]
                + [
                    f"{platform}/Python.framework/{i}"
                    for platform in ("ios-arm64", "ios-arm64_x86_64-simulator")
                    for i in ("Python", "Info.plist", "Headers/Python.h")
                ]
                + [
                    f"{directory}/python3.15/lib-dynload/{i}"
                    for directory, tag in (
                        ("ios-arm64/lib-arm64", "iphoneos"),
                        ("ios-arm64_x86_64-simulator/lib-arm64", "iphonesimulator"),
                        ("ios-arm64_x86_64-simulator/lib-x86_64", "iphonesimulator"),
                    )
                    for i in (f"zlib.cpython-315-{tag}.so", f"_ssl.cpython-315-{tag}.so", "_ssl.xcprivacy")
                ]
            ),
        )

    def test_module_missing_for_one_architecture_is_refused(self) -> None:
        files = list_ios_framework()
        files.remove("ios-arm64_x86_64-simulator/lib-x86_64/python3.15/lib-dynload/zlib.cpython-315-iphonesimulator.so")

        with self.assertRaisesRegex(PrebuiltError, "lib-x86_64.*zlib"):
            prebuilt.ios_framework_files(files, {"zlib", "_ssl"})

    def test_architecture_without_modules_is_refused(self) -> None:
        files = [i for i in list_ios_framework() if "/lib-x86_64/" not in i]

        with self.assertRaisesRegex(PrebuiltError, "lib-x86_64.*ios-sim-x86_64"):
            prebuilt.ios_framework_files(files, {"zlib", "_ssl"})

    def test_missing_framework_is_refused(self) -> None:
        files = list_ios_framework()
        files.remove("ios-arm64/Python.framework/Python")

        with self.assertRaisesRegex(PrebuiltError, "ios-arm64/Python.framework"):
            prebuilt.ios_framework_files(files, {"zlib", "_ssl"})

    def test_every_architecture_has_a_slice(self) -> None:
        """Each iOS architecture the build knows has a place in the XCframework, as the per-architecture tasks need."""

        from renpybuild.__main__ import known_platforms

        self.assertEqual(set(prebuilt.IOS_SLICES), {i.arch for i in known_platforms if i.platform == "ios"})


class IOSSymbolTests(unittest.TestCase):
    """Finding Python symbols the iOS static libraries need that nothing provides."""

    def test_parses_symbols_and_skips_headers(self) -> None:
        output = "\nlibrenpy.a(core.o):\n_PyLong_FromLong\n__Py_NoneStruct\n\nPython (for architecture arm64):\n_SDL_Init\n"

        self.assertEqual(prebuilt.parse_nm_symbols(output), {"_PyLong_FromLong", "__Py_NoneStruct", "_SDL_Init"})

    def test_reports_only_missing_python_symbols(self) -> None:
        undefined = {"_PyLong_FromLong", "__PyObject_Hidden", "_PyInit_renpy", "_SDL_Init", "_Pythagoras_x", "_malloc"}
        defined = {"_PyLong_FromLong", "_PyInit_renpy"}

        self.assertEqual(prebuilt.unresolved_python_symbols(undefined, defined), ["_Pythagoras_x", "__PyObject_Hidden"])

    def test_nothing_missing(self) -> None:
        self.assertEqual(prebuilt.unresolved_python_symbols({"_PyLong_FromLong", "_free"}, {"_PyLong_FromLong"}), [])


class KeptDirectoryTests(DirectoryTestCase):
    """Keeping a directory while the tree around it is replaced."""

    def make_tree(self, name: str, content: str) -> Path:
        """Creates the directory `name` in the test directory, holding one file with `content`."""

        path = self.directory / name
        path.mkdir(parents=True)
        (path / "file").write_text(content)

        return path

    def test_saved_and_restored_over_a_replacement(self) -> None:
        directory = self.make_tree("tree/kept", "original")
        saved = self.directory / "kept.saved"

        prebuilt.save_directory(directory, saved)
        self.assertFalse(directory.exists())

        self.make_tree("tree/kept", "from the replacement")
        prebuilt.restore_directory(directory, saved)

        self.assertEqual((directory / "file").read_text(), "original")
        self.assertFalse(saved.exists())

    def test_earlier_saved_copy_wins_over_what_is_in_place(self) -> None:
        """After an interruption, the saved copy is complete and the directory in place may not be."""

        directory = self.make_tree("tree/kept", "partial")
        saved = self.make_tree("kept.saved", "complete")

        prebuilt.save_directory(directory, saved)
        self.assertEqual((saved / "file").read_text(), "complete")

        prebuilt.restore_directory(directory, saved)
        self.assertEqual((directory / "file").read_text(), "complete")
        self.assertFalse(saved.exists())

    def test_nothing_to_keep(self) -> None:
        directory = self.directory / "tree/kept"
        saved = self.directory / "kept.saved"

        prebuilt.save_directory(directory, saved)
        self.make_tree("tree/kept", "from the replacement")
        prebuilt.restore_directory(directory, saved)

        self.assertEqual((directory / "file").read_text(), "from the replacement")


class MacTests(unittest.TestCase):
    """Merging the macOS slices and checking their minimum OS."""

    def test_equal_slices_pair(self) -> None:
        self.assertEqual(prebuilt.pair_for_lipo(["b.so", "a.dylib"], ["a.dylib", "b.so"]), ["a.dylib", "b.so"])

    def test_differing_slices_are_an_error(self) -> None:
        with self.assertRaisesRegex(PrebuiltError, "only in x86_64.*_scproxy.*only in arm64.*extra"):
            prebuilt.pair_for_lipo(["a.so", "_scproxy.so"], ["a.so", "extra.so"])

    # As llvm-otool -l prints it for python-build-standalone's libpython, including the version of the tool that
    # built it and a source version, neither of which is an OS version.
    BUILD_VERSION = """
Load command 9
      cmd LC_BUILD_VERSION
  cmdsize 32
 platform 1
      sdk 15.0
    minos {minos}
   ntools 1
     tool 4
  version 23.1.3
Load command 10
      cmd LC_SOURCE_VERSION
  cmdsize 16
  version 99.0
"""

    VERSION_MIN = """
Load command 8
      cmd LC_VERSION_MIN_MACOSX
  cmdsize 16
  version {minos}
      sdk 10.15
"""

    def test_supported_minimum_passes(self) -> None:
        prebuilt.check_min_os(self.BUILD_VERSION.format(minos="10.15"), "10.15", "a.dylib")
        prebuilt.check_min_os(self.BUILD_VERSION.format(minos="10.9"), "10.15", "a.dylib")
        prebuilt.check_min_os(self.VERSION_MIN.format(minos="10.13"), "10.15", "a.dylib")

    def test_newer_minimum_fails(self) -> None:
        """Compared as numbers: 10.9 is older than 10.15, and 11.0 is newer."""

        with self.assertRaisesRegex(PrebuiltError, "a.dylib.*11.0.*10.15"):
            prebuilt.check_min_os(self.BUILD_VERSION.format(minos="11.0"), "10.15", "a.dylib")

    def test_any_slice_of_a_universal_binary_can_fail(self) -> None:
        output = self.BUILD_VERSION.format(minos="10.15") + self.BUILD_VERSION.format(minos="12.0")

        with self.assertRaisesRegex(PrebuiltError, "12.0"):
            prebuilt.check_min_os(output, "11.0", "a.dylib")

    def test_missing_version_fails(self) -> None:
        """A version in some other load command must not stand in for the minimum OS."""

        output = "Load command 0\n      cmd LC_SEGMENT_64\nLoad command 1\n      cmd LC_SOURCE_VERSION\n  version 0.0\n"

        with self.assertRaisesRegex(PrebuiltError, "Could not find.*a.dylib"):
            prebuilt.check_min_os(output, "10.15", "a.dylib")


class WebTests(unittest.TestCase):
    """The --web-async modes."""

    def test_known_modes(self) -> None:
        self.assertEqual(prebuilt.check_web_async("jspi"), "jspi")
        self.assertEqual(prebuilt.check_web_async("asyncify"), "asyncify")

    def test_unknown_mode_is_an_error(self) -> None:
        with self.assertRaisesRegex(PrebuiltError, "JSPI"):
            prebuilt.check_web_async("JSPI")

    def test_only_asyncify_uses_the_tail_calling_interpreter(self) -> None:
        self.assertEqual(prebuilt.web_configure_args("asyncify"), ["--with-tail-call-interp"])
        self.assertEqual(prebuilt.web_configure_args("jspi"), [])

    def test_jspi_compiles_without_javascript_exception_support(self) -> None:
        """JSPI cannot suspend through the JavaScript frames of emscripten's default setjmp and exceptions."""

        self.assertEqual(prebuilt.web_compile_args("jspi"), ["-fwasm-exceptions", "-sSUPPORT_LONGJMP=wasm"])
        self.assertEqual(prebuilt.web_exception_args("jspi"), ["-fwasm-exceptions"])
        self.assertEqual(prebuilt.web_compile_args("asyncify"), [])
        self.assertEqual(prebuilt.web_exception_args("asyncify"), ["-fexceptions"])

    def test_link_arguments(self) -> None:
        self.assertEqual(prebuilt.web_link_args("jspi", ["main", "f"]), ["-sJSPI=1"])

        args = prebuilt.web_link_args("asyncify", ["main", "f"])

        self.assertIn("-sASYNCIFY=1", args)
        self.assertIn("-sASYNCIFY_ONLY=['main','f']", args)
        self.assertNotIn("-sJSPI=1", args)

    def test_asyncify_list_names_both_forms_of_each_function(self) -> None:
        """A function called through a pointer only exists under the name the cast emulation gives its copy."""

        self.assertEqual(
            prebuilt.web_asyncify_only(["main", "_TAIL_CALL_*", "main"]),
            ["main", "_TAIL_CALL_*", "byn$fpcast-emu$main", "byn$fpcast-emu$_TAIL_CALL_*"],
        )

    def test_asyncify_list_covers_the_interpreter(self) -> None:
        """Without the loop and the per-instruction functions, no Python code could yield."""

        names = prebuilt.web_asyncify_only()

        for name in ["main", "_PyEval_EvalFrameDefault", "byn$fpcast-emu$_TAIL_CALL_*"]:
            self.assertIn(name, names)

        self.assertIn("-sASYNCIFY_ONLY=[" + ",".join(f"'{i}'" for i in names) + "]", prebuilt.web_link_args("asyncify", names))

    def test_python_waits_through_jspi_only_in_the_jspi_mode(self) -> None:
        """An Asyncify runtime must not use Python's JSPI read and poll, even in a browser that has JSPI."""

        self.assertEqual(prebuilt.web_python_args("jspi"), ["-DRENPY_EMSCRIPTEN_JSPI"])
        self.assertEqual(prebuilt.web_python_args("asyncify"), [])

    def test_python_inputs_change_with_everything_that_changes_the_build(self) -> None:
        jspi = prebuilt.web_python_inputs("jspi", ["_sqlite3"])

        self.assertNotEqual(jspi, prebuilt.web_python_inputs("asyncify", ["_sqlite3"]))
        self.assertNotEqual(jspi, prebuilt.web_python_inputs("jspi", ["_sqlite3", "_bz2"]))
        self.assertEqual(jspi, prebuilt.web_python_inputs("jspi", ("_sqlite3",)))

        for argument in ["-fwasm-exceptions", "-sSUPPORT_LONGJMP=wasm", "-DRENPY_EMSCRIPTEN_JSPI", "without-_sqlite3"]:
            self.assertIn(argument, jspi)

        self.assertIn("--with-tail-call-interp", prebuilt.web_python_inputs("asyncify"))

    def test_python_is_compiled_again_without_its_marker_or_with_another_stamp(self) -> None:
        """`rebuild`, `clean --platform web` and a change of mode remove the marker but leave the stamp."""

        self.assertFalse(prebuilt.needs_source_build("a\n", "a\n", completed=True))
        self.assertTrue(prebuilt.needs_source_build("a\n", "a\n", completed=False))
        self.assertTrue(prebuilt.needs_source_build("a\n", "b\n", completed=True))
        self.assertTrue(prebuilt.needs_source_build(None, "a\n", completed=True))

    def test_every_mode_function_refuses_an_unknown_mode(self) -> None:
        calls = [
            lambda: prebuilt.web_configure_args("none"),
            lambda: prebuilt.web_compile_args("none"),
            lambda: prebuilt.web_exception_args("none"),
            lambda: prebuilt.web_link_args("none", []),
            lambda: prebuilt.web_mode_stamp("none"),
            lambda: prebuilt.web_python_args("none"),
            lambda: prebuilt.web_python_inputs("none"),
            lambda: prebuilt.fill_web_async(prebuilt.WEB_ASYNC_PLACEHOLDER, "none"),
        ]

        for number, call in enumerate(calls):
            with self.subTest(call=number), self.assertRaisesRegex(PrebuiltError, "none"):
                call()

    def test_page_script_is_told_the_mode(self) -> None:
        script = 'const WEB_ASYNC = "@WEB_ASYNC@";\n'

        self.assertEqual(prebuilt.fill_web_async(script, "jspi"), 'const WEB_ASYNC = "jspi";\n')
        self.assertEqual(prebuilt.fill_web_async(script, "asyncify"), 'const WEB_ASYNC = "asyncify";\n')

    def test_page_script_without_one_placeholder_is_an_error(self) -> None:
        """Without the placeholder the page would not check the browser at all."""

        for script in ["", 'a = "@WEB_ASYNC@"; b = "@WEB_ASYNC@";']:
            with self.subTest(script=script), self.assertRaisesRegex(PrebuiltError, "exactly once"):
                prebuilt.fill_web_async(script, "jspi")

    def test_shipped_page_script_has_the_placeholder(self) -> None:
        script = (Path(__file__).parent.parent / "runtime" / "web" / "renpy-pre.js").read_text()

        self.assertIn('const WEB_ASYNC = "jspi";', prebuilt.fill_web_async(script, "jspi"))


class WebModeSwitchTests(DirectoryTestCase):
    """Rebuilding the web libraries when --web-async changes."""

    MARKERS: list[str] = [
        "build-sdl3.web-wasm",
        "build_web-python3.web-wasm",
        "python3_web-pythonlib.web",
        "emsdk-toolchain.web-wasm",
        "embuilder-toolchain.web-wasm",
        "build-sdl3.linux-x86_64",
        "python3-pythonlib.host",
    ]

    WEB_LIBRARY_MARKERS: list[str] = ["build-sdl3.web-wasm", "build_web-python3.web-wasm", "python3_web-pythonlib.web"]

    def setUp(self) -> None:
        super().setUp()

        self.complete = self.directory / "complete"
        self.complete.mkdir()
        self.stamp = self.directory / "install" / prebuilt.WEB_MODE_STAMP

        for name in self.MARKERS:
            (self.complete / name).write_text("")

    def list_markers(self) -> list[str]:
        """Returns the names of the completion markers that remain."""

        return sorted(i.name for i in self.complete.iterdir())

    def test_matching_stamp_keeps_everything(self) -> None:
        self.assertEqual(prebuilt.web_markers_to_invalidate(prebuilt.web_mode_stamp("jspi"), "jspi", self.MARKERS), [])

    def test_other_mode_or_no_stamp_rebuilds_web_but_not_the_compiler(self) -> None:
        for stamp_text in [None, "", prebuilt.web_mode_stamp("asyncify"), "jspi\n"]:
            with self.subTest(stamp_text=stamp_text):
                self.assertEqual(
                    prebuilt.web_markers_to_invalidate(stamp_text, "jspi", self.MARKERS),
                    sorted(self.WEB_LIBRARY_MARKERS),
                )

    def test_first_build_removes_markers_and_records_the_mode(self) -> None:
        """A tree built before the stamp existed has libraries of an unknown mode."""

        removed = prebuilt.reset_web_mode(self.stamp, self.complete, "jspi")

        self.assertEqual(removed, sorted(self.WEB_LIBRARY_MARKERS))
        self.assertEqual(self.list_markers(), sorted(set(self.MARKERS) - set(self.WEB_LIBRARY_MARKERS)))
        self.assertEqual(self.stamp.read_text(), prebuilt.web_mode_stamp("jspi"))

    def test_same_mode_again_changes_nothing(self) -> None:
        prebuilt.reset_web_mode(self.stamp, self.complete, "jspi")
        (self.complete / "build-sdl3.web-wasm").write_text("")

        self.assertEqual(prebuilt.reset_web_mode(self.stamp, self.complete, "jspi"), [])
        self.assertIn("build-sdl3.web-wasm", self.list_markers())

    def test_switching_mode_rebuilds(self) -> None:
        prebuilt.reset_web_mode(self.stamp, self.complete, "jspi")
        (self.complete / "build-sdl3.web-wasm").write_text("")

        self.assertEqual(prebuilt.reset_web_mode(self.stamp, self.complete, "asyncify"), ["build-sdl3.web-wasm"])
        self.assertEqual(self.stamp.read_text(), prebuilt.web_mode_stamp("asyncify"))

    def test_interrupted_reset_starts_over(self) -> None:
        """If removing a marker fails partway, no stamp may remain to say the libraries match the mode."""

        prebuilt.reset_web_mode(self.stamp, self.complete, "jspi")

        for name in self.WEB_LIBRARY_MARKERS:
            (self.complete / name).write_text("")

        # A directory in place of a marker makes its removal fail.
        (self.complete / "build-sdl3.web-wasm").unlink()
        (self.complete / "build-sdl3.web-wasm").mkdir()

        with self.assertRaises(OSError):
            prebuilt.reset_web_mode(self.stamp, self.complete, "asyncify")

        self.assertFalse(self.stamp.exists())

        (self.complete / "build-sdl3.web-wasm").rmdir()
        (self.complete / "build-sdl3.web-wasm").write_text("")

        self.assertEqual(prebuilt.reset_web_mode(self.stamp, self.complete, "asyncify"), sorted(self.WEB_LIBRARY_MARKERS))

    def test_missing_complete_directory_only_records_the_mode(self) -> None:
        self.assertEqual(prebuilt.reset_web_mode(self.stamp, self.directory / "absent", "jspi"), [])
        self.assertEqual(self.stamp.read_text(), prebuilt.web_mode_stamp("jspi"))

    def test_unknown_mode_changes_nothing(self) -> None:
        with self.assertRaises(PrebuiltError):
            prebuilt.reset_web_mode(self.stamp, self.complete, "none")

        self.assertEqual(self.list_markers(), sorted(self.MARKERS))


if __name__ == "__main__":
    unittest.main()
