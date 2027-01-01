"""Tests for tasks/pythonlib.py, which builds the standard library Ren'Py ships."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from renpybuild.context import Context
from tasks.pythonlib import build_stdlib


ROOT = Path(__file__).resolve().parents[1]

# The unpacked Python whose standard library and compiler a build uses.
HOST_PYTHON = ROOT / os.environ.get("RENPY_BUILD_TMP", "tmp") / "prebuilt" / "host" / "python"

# Imports calendar from the directory in argv[1], with a strftime that handles %OB and %Ob as argv[2] says, and
# prints the names it provides. datetime.date can't be changed, so a subclass takes its place.
PROBE = """
import datetime, json, sys

directory, mode = sys.argv[1:]
real_date = datetime.date

class Date(real_date):
    def strftime(self, format):
        if "%O" in format:
            if mode == "reject":
                raise ValueError("Invalid format string")
            return "standalone " + super().strftime(format.replace("%O", "%"))
        return super().strftime(format)

datetime.date = Date
sys.path.insert(0, directory)

import calendar

print(json.dumps({
    "file": calendar.__file__,
    "name": list(calendar.standalone_month_name),
    "abbr": list(calendar.standalone_month_abbr),
}))
"""


@unittest.skipUnless(HOST_PYTHON.is_dir(), "A build has not unpacked the host Python.")
class CalendarTests(unittest.TestCase):
    """The calendar module a build ships, made from the real one in a library that holds nothing else."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = Path(directory.name)

        environment = patch.dict(os.environ, {"RENPY_BUILD_TMP": str(tmp / "tmp")})
        environment.start()
        self.addCleanup(environment.stop)

        (self.python,) = HOST_PYTHON.glob("bin/python3.[0-9][0-9]")
        (library,) = HOST_PYTHON.glob("lib/python3.[0-9][0-9]")
        self.lib = tmp / "lib"
        self.lib.mkdir()
        shutil.copy(library / "calendar.py", self.lib)
        self.dist = tmp / "dist"
        self.dist.mkdir()

        context = Context("linux", "x86_64", ROOT, argparse.Namespace())
        context.set_names("host", "python3", "pythonlib")
        context.var("hostpython", self.python)
        context.var("pythonver", library.name)
        context.var("pycver", library.name.removeprefix("python").replace(".", ""))

        self.original = (self.lib / "calendar.py").read_bytes()
        build_stdlib(context, [self.lib], self.dist, strict=False)

    def import_calendar(self, mode: str) -> dict:
        """Imports the built calendar where strftime treats %OB as `mode` says, and returns what PROBE prints."""

        command = [str(self.python), "-I", "-c", PROBE, str(self.dist), mode]
        result = subprocess.run(command, capture_output=True, text=True, env={"LC_ALL": "C"})
        self.assertEqual(result.returncode, 0, result.stderr)

        names = json.loads(result.stdout)
        self.assertEqual(names["file"], str(self.dist / "calendar.pyc"))
        return names

    def test_falls_back_when_strftime_rejects_standalone_names(self) -> None:
        """Wine's strftime raises ValueError for %OB, so the ordinary month names are used instead."""

        names = self.import_calendar("reject")
        self.assertEqual(names["name"][:3], ["", "January", "February"])
        self.assertEqual(names["abbr"][:3], ["", "Jan", "Feb"])

    def test_keeps_standalone_names_where_supported(self) -> None:
        """Where strftime accepts %OB, the names it gives are still used."""

        names = self.import_calendar("accept")
        self.assertEqual(names["name"][:3], ["", "standalone January", "standalone February"])
        self.assertEqual(names["abbr"][:3], ["", "standalone Jan", "standalone Feb"])

    def test_leaves_the_source_library_alone(self) -> None:
        """The library patched from is an unpacked archive, which a later build would otherwise patch twice."""

        self.assertEqual((self.lib / "calendar.py").read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
