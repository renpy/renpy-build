"""Tests for finding the standard library's extension modules on Android, in runtime/sitecustomize.py."""

import importlib.machinery
import os
from pathlib import Path
import shutil
import sys
import sysconfig
import tempfile
import types
import unittest

from renpybuild import prebuilt
from test_sitecustomize_web import load_sitecustomize


def find_host_extension() -> tuple[str, Path] | None:
    """
    Returns the name and file of an extension module of the running Python that has not been imported, for a
    test to load from another directory, or None if this Python has none (its modules may all be built in).
    """

    dynload = Path(sysconfig.get_path("stdlib")) / "lib-dynload"
    suffix = importlib.machinery.EXTENSION_SUFFIXES[0]

    for path in sorted(dynload.glob("*" + suffix)):
        name = path.name[: -len(suffix)]

        if name not in sys.modules and name not in sys.builtin_module_names:
            return name, path

    return None


class AndroidFinderTests(unittest.TestCase):
    """The finder that maps a module name to libpymod_<module>.so in the app's native library directory."""

    sitecustomize: types.ModuleType

    @classmethod
    def setUpClass(cls) -> None:
        cls.sitecustomize = load_sitecustomize()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_names_match_the_build(self) -> None:
        """The build renames the files with its own copy of this function; the two must agree."""

        self.assertEqual(self.sitecustomize.ANDROID_MODULE_PREFIX, prebuilt.ANDROID_MODULE_PREFIX)

        for module in ["zlib", "_ssl", "_codecs_iso2022", "pyexpat"]:
            with self.subTest(module):
                self.assertEqual(self.sitecustomize.android_lib_name(module), prebuilt.android_lib_name(module))

    def test_the_runtime_exports_the_variable_that_is_read(self) -> None:
        """The C runtime sets the directory in an environment variable; both sides must use one name."""

        runtime = Path(__file__).resolve().parents[1] / "runtime"
        variable = "RENPY_ANDROID_LIB_DIR"

        self.assertIn(f'os.environ.get("{variable}")', (runtime / "sitecustomize.py").read_text())
        self.assertIn(f'setenv("{variable}", directory, 1)', (runtime / "librenpython_android.c").read_text())

    def test_finds_a_module_by_its_library_name(self) -> None:
        library = self.directory / "libpymod_zlib.so"
        library.write_bytes(b"")

        spec = self.sitecustomize.AndroidExtensionFinder(str(self.directory)).find_spec("zlib")

        self.assertIsNotNone(spec)
        self.assertEqual(spec.name, "zlib")
        self.assertEqual(spec.origin, str(library))
        self.assertIsInstance(spec.loader, importlib.machinery.ExtensionFileLoader)
        self.assertEqual(spec.loader.path, str(library))

    def test_other_names_are_left_to_the_other_finders(self) -> None:
        """A module with no library, a submodule, and a library that is not a module are all not found."""

        (self.directory / "libpymod_zlib.so").write_bytes(b"")
        (self.directory / "libpython3.15.so").write_bytes(b"")
        (self.directory / "libpymod_directory.so").mkdir()

        # A submodule is never one of these files, even if a file happens to have the name it would map to.
        (self.directory / "libpymod_zlib.sub.so").write_bytes(b"")

        finder = self.sitecustomize.AndroidExtensionFinder(str(self.directory))

        for name in ["_ssl", "zlib.sub", "python3.15", "libpython3", "directory"]:
            with self.subTest(name):
                self.assertIsNone(finder.find_spec(name))

    def test_no_finder_without_a_directory(self) -> None:
        """When the runtime could not determine the directory, imports fail in the ordinary way."""

        saved = list(sys.meta_path)
        self.addCleanup(lambda: sys.meta_path.__setitem__(slice(None), saved))

        for directory in (None, ""):
            self.sitecustomize.install_android_finder(directory)
            self.assertEqual(sys.meta_path, saved)

        self.sitecustomize.install_android_finder(str(self.directory))
        self.assertEqual(sys.meta_path[:-1], saved)
        self.assertIsInstance(sys.meta_path[-1], self.sitecustomize.AndroidExtensionFinder)

    def test_imports_a_real_module_through_the_finder(self) -> None:
        """A real extension module, renamed as the build renames it, is loaded by a plain import."""

        found = find_host_extension()

        if found is None:
            self.skipTest("This Python has no unimported extension module file to load.")

        name, path = found
        shutil.copy(path, self.directory / prebuilt.android_lib_name(name))

        saved_meta_path = list(sys.meta_path)
        saved_path = list(sys.path)

        def restore() -> None:
            sys.meta_path[:] = saved_meta_path
            sys.path[:] = saved_path
            sys.modules.pop(name, None)

        self.addCleanup(restore)

        # Nothing else may find it: the path finders are removed, and only the Android finder is added.
        sys.meta_path[:] = [i for i in sys.meta_path if not hasattr(i, "find_distributions")]
        sys.path[:] = []
        self.sitecustomize.install_android_finder(str(self.directory))

        module = importlib.import_module(name)

        self.assertEqual(os.path.dirname(module.__file__), str(self.directory))
        self.assertEqual(os.path.basename(module.__file__), prebuilt.android_lib_name(name))
