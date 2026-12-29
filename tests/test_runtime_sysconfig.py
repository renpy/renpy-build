"""Tests for runtime/sysconfig.py, the stub that replaces the sysconfig module in Ren'Py's standard library."""

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch


SYSCONFIG = Path(__file__).resolve().parents[1] / "runtime" / "sysconfig.py"


def load_stub() -> types.ModuleType:
    """Loads runtime/sysconfig.py as a private module, leaving the real sysconfig in place."""

    spec = importlib.util.spec_from_file_location("_test_renpy_sysconfig", SYSCONFIG)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ConfigVarTests(unittest.TestCase):
    """The configuration variables the standard library asks the stub for."""

    def setUp(self) -> None:
        self.stub = load_stub()

    def test_android_reports_the_python_library(self) -> None:
        """On Android, ctypes opens the library named by LDLIBRARY when it is imported."""

        expected = "libpython%d.%d.so" % sys.version_info[:2]

        with patch.object(sys, "platform", "android"):
            self.assertEqual(self.stub.get_config_var("LDLIBRARY"), expected)
            self.assertEqual(self.stub.get_config_vars()["LDLIBRARY"], expected)
            self.assertEqual(self.stub.get_config_vars("LDLIBRARY", "TZPATH"), [expected, None])

    def test_unknown_variables_are_none(self) -> None:
        """zoneinfo asks for TZPATH on every platform and accepts None, as the real sysconfig returns."""

        with patch.object(sys, "platform", "linux"):
            self.assertIsNone(self.stub.get_config_var("TZPATH"))
            self.assertIsNone(self.stub.get_config_var("LDLIBRARY"))
            self.assertEqual(self.stub.get_config_vars(), {})
