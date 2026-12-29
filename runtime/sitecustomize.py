# Copyright 2013-2020 Tom Rothamel <pytom@bishoujo.us>
#
# Permission is hereby granted, free of charge, to any person
# obtaining a copy of this software and associated documentation files
# (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

import sys
import os

# A variable giving the Ren'Py platform ########################################

RENPY_PLATFORM = os.environ.get("RENPY_PLATFORM", "unknown-unknown")
PY_RENPY_PLATFORM = "py3-" + RENPY_PLATFORM

# Extension modules on Android #################################################

ANDROID_MODULE_PREFIX = "libpymod_"
"""
The prefix of extension modules in an Android app's native library directory. Android only extracts files named
lib*.so from an APK. This is a copy of the name in renpybuild/prebuilt.py, which can't be imported here.
"""


def android_lib_name(module):
    """Returns the file name the extension module `module` is installed under on Android."""

    return ANDROID_MODULE_PREFIX + module + ".so"


class AndroidExtensionFinder:
    """
    A meta path finder for the standard library's extension modules on Android, which are in the app's native
    library directory, `directory`, as libpymod_<module>.so rather than in a directory on sys.path.
    """

    def __init__(self, directory):
        self.directory = directory

    def find_spec(self, fullname, path=None, target=None):
        """Returns the spec of the top-level extension module `fullname`, or None if no file holds it."""

        from importlib.machinery import ExtensionFileLoader, ModuleSpec

        if "." in fullname:
            return None

        filename = os.path.join(self.directory, android_lib_name(fullname))

        if not os.path.isfile(filename):
            return None

        spec = ModuleSpec(fullname, ExtensionFileLoader(fullname, filename), origin=filename)
        spec.has_location = True
        return spec

    def invalidate_caches(self):
        """Does nothing: each lookup checks the directory."""


def install_android_finder(directory):
    """
    Makes the extension modules in `directory` importable. It is None when the Android runtime could not
    determine the directory; nothing is installed then, and importing one of them raises ModuleNotFoundError.
    """

    if directory:
        sys.meta_path.append(AndroidExtensionFinder(directory))


# This comes before anything below that could import an extension module.
if RENPY_PLATFORM.startswith("android-"):
    install_android_finder(os.environ.get("RENPY_ANDROID_LIB_DIR"))

# Look for a better Python executable to set sys.executable to. ################

base = os.path.dirname(sys.executable)

PYTHON_SEARCH = [
    os.path.join(base, "lib", PY_RENPY_PLATFORM, "pythonw"),
    os.path.join(base, "lib", PY_RENPY_PLATFORM, "python"),
    os.path.join(base, "lib", PY_RENPY_PLATFORM, "pythonw.exe"),
    os.path.join(base, "lib", PY_RENPY_PLATFORM, "python.exe"),
    os.path.join(base, "pythonw"),
    os.path.join(base, "python"),
    os.path.join(base, "pythonw.exe"),
    os.path.join(base, "python.exe"),
]

for fn in PYTHON_SEARCH:
    if os.path.isfile(fn):
        sys.executable = fn
        break

# And the same thing for Ren'Py.

RENPY_SEARCH = [
    os.path.join(base, "lib", PY_RENPY_PLATFORM, "renpy"),
    os.path.join(base, "lib", PY_RENPY_PLATFORM, "renpy.exe"),
    os.path.join(base, "renpy"),
    os.path.join(base, "renpy.exe"),
]

for fn in RENPY_SEARCH:
    if os.path.isfile(fn):
        sys.renpy_executable = fn
        break

# Submodule importing ##########################################################

# Allow Python to import submodules.
import importlib.machinery
import importlib.util


class BuiltinSubmoduleImporter:
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if path is None:
            return None

        if "." not in fullname:
            return None

        if fullname not in sys.builtin_module_names:
            return None

        i = importlib.machinery.BuiltinImporter
        return importlib.util.spec_from_loader(fullname, i, origin=i._ORIGIN)


sys.meta_path.append(BuiltinSubmoduleImporter)

# Windows Startup ##############################################################

import io


class NullIOBase(io.RawIOBase):
    def fileno(self):
        return 0

    def seek(self, offset, whence=0):
        return 0

    def truncate(self, size=None):
        return 0

    def readinto(self, b):
        return 0

    def readable(self):
        return True

    def write(self, b):
        return len(b)

    def writable(self):
        return True


null_io = NullIOBase()

if sys.stdout is None:
    sys.stdout = io.TextIOWrapper(null_io, encoding="utf-8", line_buffering=True)

if sys.stderr is None:
    sys.stderr = io.TextIOWrapper(null_io, encoding="utf-8", line_buffering=True)


# Android Startup ##############################################################

if RENPY_PLATFORM.startswith("android-"):
    import androidembed

    class LogFile:
        def __init__(self):
            self.buffer = ""

        def write(self, s):
            s = s.replace("\0", "\\0")
            s = self.buffer + s

            lines = s.split("\n")

            for l in lines[:-1]:
                androidembed.log(l)

            self.buffer = lines[-1]

        def flush(self):
            return

    sys.stdout = sys.stderr = LogFile()

    print("Logging start.")


# iOS Startup ##################################################################

if RENPY_PLATFORM.startswith("ios-"):
    import iossupport as iossupport

# Web ##########################################################################


# The minimum time, in seconds, between yields to the browser while unpacking the web archive, other than the first
# and last. This matches the interval Ren'Py uses while loading scripts.
WEB_UNPACK_YIELD_INTERVAL = 0.015


def unpack_web(archive="/game.zip", root="/"):
    """
    This unpacks the web archive at `archive` into the directory `root`.

    Progress is reported to the page every 25 entries and on the last one. At those points, this yields to the
    browser so it can draw the progress bar and handle events, but only on the first and last, or when more than
    WEB_UNPACK_YIELD_INTERVAL seconds have passed since the previous yield returned. Each yield takes a few
    milliseconds, so yielding every 25 entries made unpacking games with many small files much slower.
    """

    import zipfile
    import emscripten
    import calendar
    import time

    print()
    print("Unpacking...")

    zf = zipfile.ZipFile(archive, "r")

    infolist = zf.infolist()

    # The time.perf_counter() value when the last yield returned, or None before the first.
    last_yield = None

    for i, zi in enumerate(infolist):
        zf.extract(zi, root)

        # Restore file modification time as zipfile does not
        mtime = calendar.timegm(zi.date_time + (0, 0, -1))
        os.utime(os.path.join(root, zi.filename), (mtime, mtime))

        if i % 25 == 0 or i == len(infolist) - 1:
            emscripten.run_script(f"""progress({i + 1}, {len(infolist)});""")

            if (
                last_yield is None
                or i == len(infolist) - 1
                or time.perf_counter() - last_yield > WEB_UNPACK_YIELD_INTERVAL
            ):
                emscripten.sleep(0)
                last_yield = time.perf_counter()

    zf.close()


def web_atexit():
    """
    This is called when the web version exits.
    """

    import emscripten

    emscripten.run_script("""atExit();""")


class WebBrowserController:
    """
    This is a browser object that can be used to open URLs.
    """

    def open(self, url, new=0, autoraise=True):
        import emscripten
        import json

        emscripten.run_script(f"""window.open({json.dumps(url)}, '_blank');""")

    def open_new(self, url):
        return self.open(url, new=1)

    def open_new_tab(self, url):
        return self.open(url, new=2)


if RENPY_PLATFORM.startswith("web-"):
    unpack_web()

    import atexit

    atexit.register(web_atexit)

    import webbrowser

    webbrowser.register("web", WebBrowserController, preferred=True)

# Platform specific python path. ###############################################


pythonlib = os.path.dirname(__file__)
sys.path = [pythonlib + "/site-packages", pythonlib]

sys.path.append(pythonlib + "/../" + PY_RENPY_PLATFORM)

# Look for binary libraries in MacOS on mac.
if RENPY_PLATFORM.startswith("mac-"):
    sys.path.append(os.path.dirname(sys.executable))

# On iOS, the app's build leaves a .fwork file here for each extension module, naming the framework that holds it.
if RENPY_PLATFORM.startswith("ios-"):
    sys.path.append(pythonlib + "/lib-dynload")

sys.path = [os.path.abspath(i) for i in sys.path]
