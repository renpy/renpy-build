"""Tests for unpacking the game archive in runtime/sitecustomize.py on the web."""

import calendar
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile


SITECUSTOMIZE = Path(__file__).resolve().parents[1] / "runtime" / "sitecustomize.py"

# The number of archive entries. Progress checkpoints fall on entries 1, 26, 51, 76, and 101, and on the last entry,
# 102, which is deliberately not on the every-25 cadence.
ENTRIES = 102

# The (done, total) values reported to the page's progress bar, every 25 entries and on the last one.
CHECKPOINTS = [(1, ENTRIES), (26, ENTRIES), (51, ENTRIES), (76, ENTRIES), (101, ENTRIES), (102, ENTRIES)]

# How far the fake clock jumps during each yield. It is far longer than the yield interval, so a yield would follow
# every checkpoint if time spent yielding were counted as work.
SLEEP_SECONDS = 1.0

# A fixed modification time for archive entries, which unpacking must restore.
DATE_TIME = (2024, 5, 6, 7, 8, 10)


def load_sitecustomize() -> types.ModuleType:
    """
    Loads runtime/sitecustomize.py as a private module. Its top level replaces sys.path, appends to sys.meta_path,
    and may set sys.executable and sys.renpy_executable from files next to the interpreter, so all of these are
    restored afterwards. RENPY_PLATFORM is unset so no platform startup code runs.
    """

    saved_path = sys.path
    saved_path_contents = list(saved_path)
    saved_meta_path = list(sys.meta_path)
    saved_executable = sys.executable
    missing = object()
    saved_renpy_executable = getattr(sys, "renpy_executable", missing)

    try:
        with patch.dict(os.environ):
            os.environ.pop("RENPY_PLATFORM", None)
            spec = importlib.util.spec_from_file_location("_test_sitecustomize", SITECUSTOMIZE)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    finally:
        saved_path[:] = saved_path_contents
        sys.path = saved_path
        sys.meta_path[:] = saved_meta_path
        sys.executable = saved_executable

        if saved_renpy_executable is missing:
            if hasattr(sys, "renpy_executable"):
                del sys.renpy_executable
        else:
            sys.renpy_executable = saved_renpy_executable

    return module


class FakeClock:
    """
    Stands in for time.perf_counter(). Each read advances it by `seconds_per_read`, standing for the work done since
    the previous read, and each yield advances it by SLEEP_SECONDS.
    """

    def __init__(self, seconds_per_read: float) -> None:
        self.now: float = 1000.0
        self.seconds_per_read: float = seconds_per_read

    def perf_counter(self) -> float:
        self.now += self.seconds_per_read
        return self.now


class FakeEmscripten(types.ModuleType):
    """Stands in for the emscripten module, recording progress updates and yields in one ordered log."""

    def __init__(self) -> None:
        super().__init__("emscripten")
        self.log: list[tuple[str, str | int]] = []
        self.clock: FakeClock | None = None

    def run_script(self, script: str) -> None:
        self.log.append(("run_script", script))

    def sleep(self, ms: int) -> None:
        self.log.append(("sleep", ms))

        if self.clock is not None:
            self.clock.now += SLEEP_SECONDS


class UnpackWebTests(unittest.TestCase):
    """Drive unpack_web on a small archive with a fake emscripten module and a controlled clock."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.sitecustomize = load_sitecustomize()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

        self.archive = self.directory / "game.zip"
        self.root = self.directory / "root"
        self.root.mkdir()

        with zipfile.ZipFile(self.archive, "w") as zf:
            for i in range(ENTRIES):
                zf.writestr(zipfile.ZipInfo(f"game/{i:03d}.txt", DATE_TIME), f"file {i}")

        self.emscripten = FakeEmscripten()
        modules = patch.dict(sys.modules, {"emscripten": self.emscripten})
        modules.start()
        self.addCleanup(modules.stop)

    def unpack(self, seconds_per_clock_read: float) -> list[tuple[str, object]]:
        """
        Unpacks the archive with a FakeClock advancing by `seconds_per_clock_read` per read, and returns the log of
        progress updates (as (done, total)) and yields, in order.
        """

        clock = FakeClock(seconds_per_clock_read)
        self.emscripten.clock = clock

        with patch("time.perf_counter", clock.perf_counter):
            self.sitecustomize.unpack_web(archive=str(self.archive), root=str(self.root))

        result = []

        for kind, value in self.emscripten.log:
            if isinstance(value, str):
                done, total = value.removeprefix("progress(").removesuffix(");").split(", ")
                value = (int(done), int(total))

            result.append((kind, value))

        return result

    def test_yields_when_interval_has_passed_since_last_yield_returned(self) -> None:
        """
        Every checkpoint reports progress, the first and last always yield, and an intermediate one yields only when
        more than 15 ms of work has passed since the previous yield returned.
        """

        cases = [
            # The clock never advances, so only the forced first and last yields happen.
            ("no_time_passes", 0.0, {0, 5}),
            # 10 ms per read: one checkpoint sees 10 ms and skips, the next sees 20 ms and yields. Fails if elapsed
            # time restarts at skipped checkpoints (no yield until the last) or if the time spent in the yield counts
            # as work (a yield at every checkpoint).
            ("work_accumulates", 0.010, {0, 2, 4, 5}),
            # 20 ms per read is more than the interval, so every checkpoint yields.
            ("slow_work", 0.020, {0, 1, 2, 3, 4, 5}),
        ]

        for label, seconds_per_read, yielding in cases:
            with self.subTest(label=label):
                self.emscripten.log.clear()

                log = self.unpack(seconds_per_read)

                expected = []

                for index, checkpoint in enumerate(CHECKPOINTS):
                    expected.append(("run_script", checkpoint))

                    if index in yielding:
                        expected.append(("sleep", 0))

                self.assertEqual(log, expected)

    def test_unpacks_files_with_modification_times(self) -> None:
        self.unpack(0.0)

        mtime = calendar.timegm(DATE_TIME + (0, 0, -1))

        for i in range(ENTRIES):
            with self.subTest(entry=i):
                path = self.root / "game" / f"{i:03d}.txt"
                self.assertEqual(path.read_text(), f"file {i}")
                self.assertEqual(path.stat().st_mtime, mtime)


if __name__ == "__main__":
    unittest.main()
