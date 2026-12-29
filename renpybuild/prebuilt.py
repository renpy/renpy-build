"""
Decisions about the prebuilt Python distributions Ren'Py is built on.

Ren'Py does not compile CPython for most platforms. It downloads python-build-standalone archives for Linux, Windows
and macOS, and python.org packages for Android and iOS, and takes the shared libpython, the headers and a selection
of extension modules from them. This module pins those archives and holds the logic that decides what to download,
unpack, keep and delete. Everything here takes plain values and returns what to do, so that it can be tested without
a network or a build tree; the tasks only wire these functions to the filesystem and the toolchain.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

PYTHON_VERSION: str = "3.15.3"
"""The Python version every platform runs."""

PYTHON_VER: str = "python3.15"
"""The name of the versioned library and include directories."""

PYC_VER: str = "315"
"""The version as it appears in cache tags and DLL names."""

PBS_RELEASE: str = "20261215"
"""The python-build-standalone release the desktop archives come from."""

PBS_URL: str = "https://github.com/astral-sh/python-build-standalone/releases/download"
PYTHON_ORG_URL: str = "https://www.python.org/ftp/python"

DOWNLOAD_TIMEOUT: tuple[int, int] = (30, 120)
"""Seconds to wait to connect, and for each read, when downloading."""

DOWNLOAD_DEADLINE: int = 1800
"""Seconds a single download may take in total, which bounds a server that keeps trickling data."""


class PrebuiltError(Exception):
    """Raised when a prebuilt archive, or what was unpacked from it, can't be used. The message is for the user."""


@dataclass(frozen=True)
class Archive:
    """One pinned download."""

    target: str
    """The target the archive is for, such as "linux-x86_64", or "host", "ios" or "source"."""

    url: str
    """Where the archive is downloaded from."""

    filename: str
    """The file name under tmp/tars. It contains the version and release, so a new pin never reuses an old file."""

    sha256: str
    """The expected digest of the archive."""

    python_version: str
    """The Python version the archive contains."""


def pbs(target: str, triple: str, sha256: str) -> Archive:
    """Returns the record of the stripped python-build-standalone archive for `triple`."""

    filename = f"cpython-{PYTHON_VERSION}+{PBS_RELEASE}-{triple}-install_only_stripped.tar.gz"
    url = f"{PBS_URL}/{PBS_RELEASE}/{filename.replace('+', '%2B')}"
    return Archive(target, url, filename, sha256, PYTHON_VERSION)


def python_org(target: str, filename: str, sha256: str) -> Archive:
    """Returns the record of a file in python.org's directory for this Python version."""

    return Archive(target, f"{PYTHON_ORG_URL}/{PYTHON_VERSION}/{filename}", filename, sha256, PYTHON_VERSION)


LINUX_X86_64_SHA256 = "8b24d2ebd7326059c68fabc9101526523421fc54b3a56e89e77b113111677da5"

ARCHIVES: dict[str, Archive] = {
    a.target: a
    for a in [
        # The host Python compiles .pyc files and runs pip. It is the same file as the Linux x86_64 target's.
        pbs("host", "x86_64-unknown-linux-gnu", LINUX_X86_64_SHA256),
        pbs("linux-x86_64", "x86_64-unknown-linux-gnu", LINUX_X86_64_SHA256),
        pbs(
            "linux-aarch64",
            "aarch64-unknown-linux-gnu",
            "f3cc37a6c2bc9e6e7b1dbae6c4b831a9c40721e06030b8421d0dc1669057e46d",
        ),
        pbs(
            "windows-x86_64",
            "x86_64-pc-windows-msvc",
            "54093039080d089b12c3f769ce81cbe7f5b1508de1b228acd9f336d5d41d01ae",
        ),
        pbs("mac-x86_64", "x86_64-apple-darwin", "db6b7cd50c3ef04829f2d188d1ca78c4c3a5779f3dc9818229d83d08686ad198"),
        pbs("mac-arm64", "aarch64-apple-darwin", "84b278fa787bc1df60ca98b94e717170ac663718e63e0babaa5777d152578646"),
        python_org(
            "android-arm64_v8a",
            f"python-{PYTHON_VERSION}-aarch64-linux-android.tar.gz",
            "d15c5fd798d5e159754a75ac7a20af3915a6204f2afa49fbc82b49eb367dbdeb",
        ),
        python_org(
            "android-x86_64",
            f"python-{PYTHON_VERSION}-x86_64-linux-android.tar.gz",
            "afa3a725a5ac5855b266d2da4e81b83971dcd85a064c42c5409943c2827d3350",
        ),
        python_org(
            "ios",
            f"python-{PYTHON_VERSION}-iOS-XCframework.tar.gz",
            "0b397be1701f9a82169a0105fb726ec094b42cf0c8e8e53a0a23eb459481278e",
        ),
        python_org(
            "source",
            f"Python-{PYTHON_VERSION}.tar.xz",
            "56662f9aa410e0477977b21dcda5f81884e5e0083c915e7259d2f4ccde4fb1a8",
        ),
    ]
}


def check_versions(records: Iterable[Archive], version: str = PYTHON_VERSION) -> None:
    """
    Raises PrebuiltError unless every record is for `version`. The standard library is shared between platforms,
    so one platform on a different Python version would run with the wrong one.
    """

    wrong = [f"{r.target} ({r.python_version})" for r in records if r.python_version != version]

    if wrong:
        raise PrebuiltError(f"These Python archives are not version {version}: {', '.join(sorted(wrong))}.")


# Migration ####################################################################

MIGRATED: frozenset[str] = frozenset({"linux", "windows", "mac", "android", "ios", "web"})
"""The platforms that have been moved to the prebuilt Python. The others can't be built until their phase lands."""

MIGRATION_PHASES: dict[str, str] = {}


def require_migrated(platform: str, migrated: Iterable[str] = MIGRATED) -> None:
    """
    Raises PrebuiltError when `platform` has not been moved to Python 3.15 yet, so that a build never mixes two
    Python versions. The "host" platform is always allowed.
    """

    if platform == "host" or platform in migrated:
        return

    phase = MIGRATION_PHASES.get(platform, "a later phase")
    raise PrebuiltError(
        f"The {platform} platform has not been moved to Python {PYTHON_VERSION} yet ({phase} of the prebuilt "
        f"Python work). Build only: {', '.join(sorted(migrated))}."
    )


def builds_python_from_source(platform: str, arch: str) -> bool:
    """
    Returns True for the targets that have no prebuilt Python, where CPython and the libraries its extension
    modules use (OpenSSL, xz, bzip2 and libffi, and on the web zlib) are still compiled.
    """

    return platform == "web" or (platform == "android" and arch == "armeabi_v7a")


def builds_library(library: str, platform: str, arch: str) -> bool:
    """
    Returns True if Ren'Py's build of `library` (one of "openssl", "xz", "bzip2", "libffi" and "zlib") is needed
    for a target. Elsewhere it is either only used by Python, which is prebuilt, or supplied by the platform:
    macOS, iOS and Android have a zlib, and macOS a libffi, for Ren'Py's own code to link against.
    """

    if library not in ("openssl", "xz", "bzip2", "libffi", "zlib"):
        raise ValueError(f"Unknown library {library!r}.")

    if library == "zlib":
        return platform in ("linux", "windows", "web")

    if builds_python_from_source(platform, arch):
        return True

    if library == "libffi":
        # pyobjus uses libffi, and iOS has none.
        return platform == "ios"

    return False


LIBRARY_FILES: dict[str, tuple[str, ...]] = {
    "zlib": ("lib/libz.a", "lib/pkgconfig/zlib.pc", "include/zlib.h", "include/zconf.h"),
    "libffi": ("lib/libffi.a", "lib/libffi.la", "lib/pkgconfig/libffi.pc", "include/ffi.h", "include/ffitarget.h"),
    "openssl": (
        "lib/libssl.a",
        "lib/libcrypto.a",
        "lib/pkgconfig/libssl.pc",
        "lib/pkgconfig/libcrypto.pc",
        "lib/pkgconfig/openssl.pc",
        "lib/cmake/OpenSSL",
        "lib/engines-3",
        "lib/ossl-modules",
        "include/openssl",
    ),
    "xz": ("lib/liblzma.a", "lib/liblzma.la", "lib/pkgconfig/liblzma.pc", "include/lzma.h", "include/lzma"),
    "bzip2": ("lib/libbz2.a", "include/bzlib.h"),
}
"""What Ren'Py's build of each library installs for linking, relative to a target's install directory."""


def obsolete_library_files(platform: str, arch: str, migrated: Iterable[str] = MIGRATED) -> list[str]:
    """
    Returns the paths, relative to a target's install directory, of the libraries and headers that builds from
    before the prebuilt Python left there and that this target no longer builds. Left in place, they would be
    linked in place of the platform's own library, or satisfy a dependency that a clean build doesn't have.

    Nothing is obsolete on a platform outside `migrated`: its old build is still the only one there is.
    """

    if platform not in migrated:
        return []

    return sorted(
        path
        for library, paths in LIBRARY_FILES.items()
        if not builds_library(library, platform, arch)
        for path in paths
    )


LIBRARY_DEPENDENTS: dict[str, frozenset[str]] = {
    "zlib": frozenset({"libpng", "sdl3_image", "ffmpeg", "assimp", "freetype", "freetypehb", "harfbuzz"}),
    # FreeType found bzip2 on its own before it was configured without it, and the other two are built on FreeType.
    "bzip2": frozenset({"freetype", "freetypehb", "harfbuzz"}),
}
"""
The task modules that were configured against Ren'Py's build of each library, and so have to be built again for a
target when that build is taken away from it. (What uses Python's headers is in PYTHON_DEPENDENT_TASKS.)
"""


def dependents_to_rebuild(
    platform: str,
    arch: str,
    present: Iterable[str],
    marker_names: Iterable[str],
    migrated: Iterable[str] = MIGRATED,
) -> list[str]:
    """
    Returns the names, among the completion markers `marker_names` of tmp/complete, of the tasks to run again for
    this target because a library they were configured against is about to be removed from it. `present` holds
    the paths from `obsolete_library_files` that still exist; a library with none left was removed by an earlier
    build, which also dealt with its dependents. Marker names have the form "<function>-<module>.<scope>".

    The caller must delete these markers before it deletes the files, so that an interrupted run repeats both.
    """

    present = set(present)
    obsolete = set(obsolete_library_files(platform, arch, migrated))
    modules: set[str] = set()

    for library, paths in LIBRARY_FILES.items():
        if present & obsolete & set(paths):
            modules |= LIBRARY_DEPENDENTS.get(library, frozenset())

    rv = []

    for name in marker_names:
        task, _, scope = name.rpartition(".")

        if scope == f"{platform}-{arch}" and task.rpartition("-")[2] in modules:
            rv.append(name)

    return sorted(rv)


# Downloading ##################################################################


def hash_file(path: Path) -> str:
    """Returns the sha256 digest of the file at `path`."""

    digest = hashlib.sha256()

    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)

    return digest.hexdigest()


def verify_file(path: Path, sha256: str) -> None:
    """Raises PrebuiltError unless the file at `path` has the digest `sha256`."""

    actual = hash_file(path)

    if actual != sha256:
        raise PrebuiltError(
            f"{path} does not have the expected contents (sha256 {actual}, expected {sha256}). "
            "Delete it to download it again, or replace it with the right file."
        )


def open_with_requests(url: str, timeout: tuple[int, int]) -> Iterator[bytes]:
    """
    Yields the body of `url` in chunks, each as soon as some data has arrived, so that the caller gets control at
    least once per read timeout however slowly the server sends. Raises an OSError, which requests' and urllib3's
    exceptions are, on any failure.
    """

    import requests
    import urllib3.exceptions

    with requests.get(url, stream=True, timeout=timeout) as r:
        r.raise_for_status()

        # iter_content() would block until a whole chunk had arrived, which a trickling server never completes.
        # Reading the raw stream bypasses requests' translation of urllib3's errors, which are not OSErrors.
        try:
            while chunk := r.raw.read1(1024 * 1024, decode_content=True):
                yield chunk
        except urllib3.exceptions.HTTPError as e:
            raise requests.exceptions.ConnectionError(e) from e


def fetch(
    url: str,
    dest: Path,
    sha256: str | None = None,
    *,
    open_url: Callable[[str, tuple[int, int]], Iterable[bytes]] = open_with_requests,
    timeout: tuple[int, int] = DOWNLOAD_TIMEOUT,
    deadline: float = DOWNLOAD_DEADLINE,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """
    Makes sure `dest` holds the file at `url`.

    A file that is already there is not downloaded again; it is checked against `sha256` (when given) and a wrong
    one is reported, not replaced, since the user may have put it there. Otherwise the body is written to a
    temporary file beside `dest`, checked, and only then renamed, so that `dest` never holds a partial or wrong
    download. A download that fails, is rejected, stalls, or takes longer than `deadline` seconds in total raises
    PrebuiltError and leaves no `dest`; nothing is retried.

    `open_url` returns the body as an iterable of chunks and raises OSError on failure; tests replace it and
    `clock`.
    """

    if dest.exists():
        if sha256 is not None:
            verify_file(dest, sha256)
        return

    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".tmp")
    start = clock()

    def fail(reason: str) -> PrebuiltError:
        partial.unlink(missing_ok=True)
        return PrebuiltError(
            f"Could not download {url}: {reason}. Run the build again to retry, or download the file yourself "
            f"and save it as {dest}."
        )

    try:
        with open(partial, "wb") as f:
            for chunk in open_url(url, timeout):
                f.write(chunk)

                if clock() - start > deadline:
                    raise fail(f"it took longer than {deadline:.0f} seconds")
    except OSError as e:
        raise fail(str(e) or type(e).__name__) from e

    if sha256 is not None:
        actual = hash_file(partial)

        if actual != sha256:
            raise fail(f"the download has sha256 {actual}, but {sha256} was expected")

    partial.rename(dest)


# Unpacking ####################################################################


def stamp_for(record: Archive, wanted: Iterable[str] = ()) -> str:
    """
    Returns the text that identifies what was unpacked for `record`: the archive and the selection of extension
    modules `wanted`. A change to either means the unpacked files are out of date.
    """

    selection = hashlib.sha256("\n".join(sorted(wanted)).encode()).hexdigest()
    return f"{record.python_version}\n{record.filename}\n{record.sha256}\n{selection}\n"


def source_build_stamp(record: Archive, wanted: Iterable[str], recipe: int, inputs: dict[str, str]) -> str:
    """
    Returns the text that identifies a Python compiled from the source archive `record`: what `stamp_for` records,
    the revision `recipe` of the build steps, and `inputs`, which maps the name of each library linked into it to
    that file's digest. A change to any of them means the compiled files are out of date.
    """

    lines = [f"recipe {recipe}"] + [f"{name} {digest}" for name, digest in sorted(inputs.items())]
    return stamp_for(record, wanted) + "\n".join(lines) + "\n"


def needs_unpack(stamp_text: str | None, record: Archive, wanted: Iterable[str] = ()) -> bool:
    """
    Returns True when the files recorded by `stamp_text` (None when there is no stamp) are not the ones `record`
    and `wanted` call for.
    """

    return stamp_text != stamp_for(record, wanted)


def read_stamp(path: Path) -> str | None:
    """Returns the text of the stamp file at `path`, or None when it doesn't exist."""

    try:
        return path.read_text()
    except FileNotFoundError:
        return None


PYTHON_DEPENDENT_TASKS: frozenset[str] = frozenset({"build-pyobjus"})
"""
The tasks, as "<function>-<module>", that compile against Python's headers and only run once. They have to run
again when the unpacked Python changes.
"""


def markers_to_invalidate(target: str, marker_names: Iterable[str]) -> list[str]:
    """
    Returns the names, among the completion markers `marker_names` of tmp/complete, of the Python-dependent tasks
    built for `target` ("<platform>-<arch>"). Marker names have the form "<function>-<module>.<scope>".
    """

    rv = []

    for name in marker_names:
        task, _, scope = name.rpartition(".")

        if scope == target and task in PYTHON_DEPENDENT_TASKS:
            rv.append(name)

    return sorted(rv)


def swap_directory(new: Path, final: Path) -> None:
    """
    Replaces the directory `final` with the directory `new`, which must be beside it. The previous `final` is moved
    aside first and deleted last, so `final` is either complete or, if this is interrupted between the two renames,
    missing; it never holds a mix of old and new files.
    """

    old = final.with_name(final.name + ".old")

    if old.exists():
        shutil.rmtree(old)

    if final.exists():
        final.rename(old)

    new.rename(final)

    if old.exists():
        shutil.rmtree(old)


# Extension modules ############################################################

COMMON_EXTENSIONS: frozenset[str] = frozenset({
    "_bisect",
    "_blake2",
    "_bz2",
    "_codecs_cn",
    "_codecs_hk",
    "_codecs_iso2022",
    "_codecs_jp",
    "_codecs_kr",
    "_codecs_tw",
    "_csv",
    "_ctypes",
    "_elementtree",
    "_heapq",
    "_hmac",
    "_json",
    "_lsprof",
    "_lzma",
    "_math_integer",
    "_md5",
    "_multibytecodec",
    "_pickle",
    "_queue",
    "_random",
    "_sha1",
    "_sha2",
    "_sha3",
    "_socket",
    "_statistics",
    "_struct",
    "_zoneinfo",
    "array",
    "binascii",
    "cmath",
    "math",
    "mmap",
    "pyexpat",
    "select",
    "unicodedata",
    "zlib",
})
"""
The standard library extension modules Ren'Py ships, where the platform's Python has them as separate files. This
is the set Ren'Py built into its own Python, plus the ones Python 3.15's standard library needs.
"""

POSIX_EXTENSIONS: frozenset[str] = frozenset({
    "_multiprocessing",
    "_posixshmem",
    "_posixsubprocess",
    "fcntl",
    "resource",
    "termios",
})

WINDOWS_EXTENSIONS: frozenset[str] = frozenset({
    "_asyncio",
    "_bz2",
    "_ctypes",
    "_elementtree",
    "_hashlib",
    "_lzma",
    "_multiprocessing",
    "_overlapped",
    "_queue",
    "_socket",
    "_ssl",
    "_zoneinfo",
    "pyexpat",
    "select",
    "unicodedata",
})
"""
The extension modules shipped on Windows, where most of COMMON_EXTENSIONS, and _winapi, msvcrt and winreg, are
built into python315.dll.
"""

ANDROID_EXTENSIONS: frozenset[str] = COMMON_EXTENSIONS | {
    "_hashlib",
    "_posixsubprocess",
    "_ssl",
    "fcntl",
    "resource",
    "termios",
}
"""
The extension modules shipped on Android. Python for Android has no _multiprocessing or _posixshmem, and
_asyncio, pwd and the others built into Linux's libpython, apart from _ssl and _hashlib, are built in here too.
"""

IOS_EXTENSIONS: frozenset[str] = COMMON_EXTENSIONS | {
    "_hashlib",
    "_ssl",
    "fcntl",
    "resource",
    "termios",
}
"""
The extension modules shipped on iOS, taken from every slice of python.org's XCframework. iOS has no subprocesses,
so there is no _posixsubprocess or _multiprocessing.
"""

WANTED_EXTENSIONS: dict[str, frozenset[str]] = {
    # _ssl, _hashlib, _asyncio, _datetime, _contextvars, _opcode, _typing and pwd are built into libpython here.
    "linux-x86_64": COMMON_EXTENSIONS | POSIX_EXTENSIONS | {"grp"},
    "linux-aarch64": COMMON_EXTENSIONS | POSIX_EXTENSIONS | {"grp"},
    "windows-x86_64": WINDOWS_EXTENSIONS,
    # As on Linux. _scproxy reads the system proxy settings for urllib.
    "mac-x86_64": COMMON_EXTENSIONS | POSIX_EXTENSIONS | {"grp", "_scproxy"},
    "mac-arm64": COMMON_EXTENSIONS | POSIX_EXTENSIONS | {"grp", "_scproxy"},
    "android-arm64_v8a": ANDROID_EXTENSIONS,
    "android-x86_64": ANDROID_EXTENSIONS,
    # Compiled from source, into the same set of files as the two prebuilt ABIs.
    "android-armeabi_v7a": ANDROID_EXTENSIONS,
}
"""The extension module files each target must provide. Modules built into that target's libpython aren't listed."""


@dataclass(frozen=True)
class Layout:
    """Where the files Ren'Py uses are inside a platform's unpacked archive."""

    root: str
    """The directory inside the archive that the other paths are relative to."""

    include: str
    """The directory of C headers."""

    extensions: str
    """The directory of extension modules."""

    libraries: tuple[str, ...]
    """The shared libraries that ship beside Ren'Py's own: libpython and what it and the extensions load."""

    link: str
    """The file Ren'Py's library is linked against to use libpython."""

    link_as: str
    """The name that file gets in the target's install/lib directory, where the linker looks for it."""


LAYOUTS: dict[str, Layout] = {
    "linux": Layout(
        root="python",
        include=f"include/{PYTHON_VER}",
        extensions=f"lib/{PYTHON_VER}/lib-dynload",
        libraries=(f"lib/lib{PYTHON_VER}.so.1.0",),
        link=f"lib/lib{PYTHON_VER}.so.1.0",
        link_as=f"lib{PYTHON_VER}.so",
    ),
    "mac": Layout(
        root="python",
        include=f"include/{PYTHON_VER}",
        extensions=f"lib/{PYTHON_VER}/lib-dynload",
        libraries=(f"lib/lib{PYTHON_VER}.dylib",),
        link=f"lib/lib{PYTHON_VER}.dylib",
        link_as=f"lib{PYTHON_VER}.dylib",
    ),
    "windows": Layout(
        root="python",
        include="include",
        extensions="DLLs",
        libraries=(
            f"python{PYC_VER}.dll",
            "vcruntime140.dll",
            "vcruntime140_1.dll",
            # Loaded by _ssl and _hashlib, and by _ctypes.
            "DLLs/libcrypto-3-x64.dll",
            "DLLs/libssl-3-x64.dll",
            "DLLs/libffi-8.dll",
        ),
        link=f"libs/python{PYC_VER}.lib",
        link_as=f"python{PYC_VER}.lib",
    ),
    "android": Layout(
        root="prefix",
        include=f"include/{PYTHON_VER}",
        extensions=f"lib/{PYTHON_VER}/lib-dynload",
        libraries=(
            f"lib/lib{PYTHON_VER}.so",
            # python.org's OpenSSL, renamed so that it can't be taken for the system's. Loaded by _ssl and _hashlib.
            "lib/libcrypto_python.so",
            "lib/libssl_python.so",
        ),
        link=f"lib/lib{PYTHON_VER}.so",
        link_as=f"lib{PYTHON_VER}.so",
    ),
    # Ren'Py's own build of Python, installed with the same layout. OpenSSL is linked statically into its modules.
    "android-armeabi_v7a": Layout(
        root="prefix",
        include=f"include/{PYTHON_VER}",
        extensions=f"lib/{PYTHON_VER}/lib-dynload",
        libraries=(f"lib/lib{PYTHON_VER}.so",),
        link=f"lib/lib{PYTHON_VER}.so",
        link_as=f"lib{PYTHON_VER}.so",
    ),
}
"""
The layout of each platform's Python: the python-build-standalone archives on desktop, and python.org's package
on Android. An entry for a single target ("<platform>-<arch>") takes precedence over its platform's.
"""


def layout_for(platform: str, arch: str) -> Layout:
    """Returns the layout of the Python used for a target."""

    return LAYOUTS.get(f"{platform}-{arch}") or LAYOUTS[platform]


MAC_MIN_OS: dict[str, str] = {"x86_64": "10.15", "arm64": "11.0"}
"""The oldest macOS each architecture's binaries may require, which is what python-build-standalone supports."""


MAC_SLICE_STAMP: str = "renpython-prebuilt.stamp"
"""
The file in a macOS architecture's install/mac directory that records the Python its files were built from. It is
removed before that architecture's Python files or Ren'Py binaries are replaced and written once both are done.
"""


def extension_name(filename: str) -> str | None:
    """
    Returns the name of the extension module in the file named `filename`, such as "zlib" for
    "zlib.cpython-315-x86_64-linux-gnu.so" or "zlib.pyd", or None if it isn't an extension module.
    """

    name, dot, rest = filename.partition(".")

    if not dot or not name:
        return None

    if rest == "pyd" or re.fullmatch(r"cpython-\d+[a-z]*(-[\w-]+)?\.so", rest):
        return name

    return None


def select_extensions(available: Iterable[str], wanted: Iterable[str]) -> list[str]:
    """
    Returns the file names in `available` that hold the extension modules named in `wanted`, sorted. Raises
    PrebuiltError when a wanted module has no file, because a Python missing one would fail at run time.
    """

    by_name = {}

    for filename in available:
        name = extension_name(filename)

        if name is not None:
            by_name[name] = filename

    wanted = set(wanted)
    missing = wanted - set(by_name)

    if missing:
        raise PrebuiltError(f"The Python archive lacks these extension modules: {', '.join(sorted(missing))}.")

    return sorted(by_name[name] for name in wanted)


OWNED_PATTERNS: tuple[str, ...] = (
    r".+\.cpython-\d+.*\.so",
    r".+\.pyd",
    r"libpymod_.+\.so",
    r"libpython.*",
    r"python\d+\.dll",
    r"lib(crypto|ssl)(-.+\.dll|_python\.so)",
    r"libffi-\d+\.dll",
    r"vcruntime.*\.dll",
)
"""Patterns matching the names of the files from a Python distribution that are installed beside Ren'Py's own."""


INSTALL_SUFFIX: str = ".new"
"""Appended to a file's name while it is being installed, before it is renamed over the previous copy."""


def stale_files(existing: Iterable[str], wanted: Iterable[str]) -> list[str]:
    """
    Returns the names in `existing`, the files of a directory Python's binaries are installed to, that came from a
    Python distribution but are not in `wanted`, the names about to be installed. Those are left over from an
    earlier build and would otherwise ship. So is such a file's "<name>.new" copy, which an interrupted install
    leaves behind. Files that match none of OWNED_PATTERNS are never returned.
    """

    wanted = set(wanted)

    def is_owned(name: str) -> bool:
        return any(re.fullmatch(pattern, name) for pattern in OWNED_PATTERNS)

    return sorted(
        name
        for name in existing
        if (name not in wanted and is_owned(name))
        or (name.endswith(INSTALL_SUFFIX) and is_owned(name.removesuffix(INSTALL_SUFFIX)))
    )


# iOS ##########################################################################


@dataclass(frozen=True)
class IOSSlice:
    """Where one of Ren'Py's iOS architectures is in python.org's XCframework."""

    slice: str
    """The directory of the XCframework slice, which holds Python.framework and the headers."""

    lib: str
    """The directory in the slice with this architecture's extension modules, as python<ver>/lib-dynload."""


IOS_SLICES: dict[str, IOSSlice] = {
    "arm64": IOSSlice("ios-arm64", "lib-arm64"),
    "sim-arm64": IOSSlice("ios-arm64_x86_64-simulator", "lib-arm64"),
    "sim-x86_64": IOSSlice("ios-arm64_x86_64-simulator", "lib-x86_64"),
}
"""The XCframework slice and architecture directory of each iOS architecture Ren'Py builds."""

IOS_SLICE_STAMP: str = "renpython-prebuilt.stamp"
"""
The file in an iOS architecture's install directory that records the Python its libraries were compiled against.
It is removed before that architecture's headers are replaced and written when its libraries are done.
"""


def ios_framework_files(files: Iterable[str], wanted: Iterable[str] = IOS_EXTENSIONS) -> list[str]:
    """
    Returns the paths to keep from python.org's XCframework, given `files`, the relative paths of all its files.
    What is kept is what an app build needs: the XCframework's Info.plist, the files in build/, each slice's
    Python.framework, and the extension modules in `wanted` with their privacy manifests. The standard library,
    the headers outside the frameworks, the compiler wrappers and the other modules are left out.

    Raises PrebuiltError when one of Ren'Py's iOS architectures has no Python.framework or no modules, or when a
    directory of modules lacks a wanted one.
    """

    wanted = set(wanted)
    files = sorted(files)
    kept: list[str] = []
    found: dict[str, set[str]] = {}

    for path in files:
        parts = path.split("/")

        if path == "Info.plist" or parts[0] == "build":
            kept.append(path)
            continue

        if len(parts) >= 3 and parts[1] == "Python.framework":
            kept.append(path)
            continue

        # <slice>/lib-<arch>/python<ver>/lib-dynload/<file>
        if len(parts) == 5 and parts[1].startswith("lib-") and parts[3] == "lib-dynload":
            directory = "/".join(parts[:4])
            modules = found.setdefault(directory, set())
            name = extension_name(parts[4])

            if name is None and parts[4].endswith(".xcprivacy"):
                # The privacy manifest of the module with the same name, which the app build installs with it.
                if parts[4][: -len(".xcprivacy")] in wanted:
                    kept.append(path)

            elif name in wanted:
                modules.add(name)
                kept.append(path)

    for arch, location in IOS_SLICES.items():
        if f"{location.slice}/Python.framework/Python" not in files:
            raise PrebuiltError(f"The iOS XCframework holds no {location.slice}/Python.framework for ios-{arch}.")

        if not any(directory.startswith(f"{location.slice}/{location.lib}/") for directory in found):
            raise PrebuiltError(
                f"The iOS XCframework holds no extension modules in {location.slice}/{location.lib} for ios-{arch}."
            )

    for directory, modules in sorted(found.items()):
        missing = wanted - modules

        if missing:
            raise PrebuiltError(f"{directory} lacks these extension modules: {', '.join(sorted(missing))}.")

    return kept


def save_directory(directory: Path, saved: Path) -> None:
    """
    Moves `directory` aside to `saved`, so that the tree holding it can be replaced; restore_directory moves it
    back. The two must be on one filesystem, so that each move is a single rename and an interruption leaves
    the contents either in place or wholly saved. If `saved` already exists, an earlier replacement was
    interrupted before the directory was moved back, and `saved` is the complete copy: it is left alone, and
    whatever is at `directory` is what restore_directory will discard.
    """

    if saved.exists():
        return

    if directory.exists():
        directory.rename(saved)


def restore_directory(directory: Path, saved: Path) -> None:
    """
    Moves what save_directory saved back to `directory`, replacing anything there. Does nothing when there was
    nothing to save.
    """

    if not saved.exists():
        return

    if directory.exists():
        shutil.rmtree(directory)

    directory.parent.mkdir(parents=True, exist_ok=True)
    saved.rename(directory)


def parse_nm_symbols(output: str) -> set[str]:
    """
    Returns the symbol names in `output`, the output of llvm-nm with --format=just-symbols. The lines that name an
    archive member or an architecture, which end with a colon, are skipped.
    """

    return {line.strip() for line in output.splitlines() if line.strip() and not line.rstrip().endswith(":")}


def unresolved_python_symbols(undefined: Iterable[str], defined: Iterable[str]) -> list[str]:
    """
    Returns the Python symbols in `undefined`, the symbols Ren'Py's static iOS libraries need, that are not in
    `defined`, the symbols those libraries and Python.framework provide. Python's symbols are the ones starting
    with Py or _Py, after the underscore every Mach-O C symbol begins with. The iOS libraries are only linked
    when an app is built in Xcode, so this is how the build finds a Python function the framework doesn't export.
    """

    defined = set(defined)

    return sorted(i for i in set(undefined) if re.match(r"__?Py", i) and i not in defined)


# Android ######################################################################

ANDROID_MODULE_PREFIX: str = "libpymod_"
"""
The prefix of extension modules in an Android app's native library directory. Android only extracts files named
lib*.so from an APK. runtime/sitecustomize.py has a copy of this, since it can't import this module.
"""


def android_lib_name(module: str) -> str:
    """Returns the file name the extension module `module` is installed under on Android."""

    return f"{ANDROID_MODULE_PREFIX}{module}.so"


def android_module_name(filename: str) -> str | None:
    """Returns the extension module the Android library `filename` holds, or None if it isn't one."""

    if filename.startswith(ANDROID_MODULE_PREFIX) and filename.endswith(".so"):
        return filename[len(ANDROID_MODULE_PREFIX) : -len(".so")] or None

    return None


def android_install_names(files: Iterable[str]) -> dict[str, str]:
    """
    Maps each of `files`, the names of the Python files to ship for an Android ABI, to the name it is installed
    under: extension modules get their libpymod_ name, and libraries keep their own. Raises PrebuiltError if a
    file would not be extracted from the APK, or if two files would get the same name.
    """

    rv: dict[str, str] = {}
    taken: dict[str, str] = {}

    for filename in sorted(files):
        module = extension_name(filename)
        installed = android_lib_name(module) if module is not None else filename

        if not (installed.startswith("lib") and installed.endswith(".so")):
            raise PrebuiltError(f"Android would not extract {filename} from an APK: its name is not lib*.so.")

        if installed in taken:
            raise PrebuiltError(f"{filename} and {taken[installed]} would both be installed as {installed}.")

        taken[installed] = filename
        rv[filename] = installed

    return rv


ANDROID_SOURCE_RECIPE: int = 1
"""
The revision of the steps that compile Python for armeabi-v7a (build_android_from_source in tasks/python3.py).
Increase it when those steps change, so that existing build trees compile it again.
"""

ANDROID_SOURCE_INPUTS: tuple[str, ...] = (
    "lib/libssl.a",
    "lib/libcrypto.a",
    "lib/libffi.a",
    "lib/liblzma.a",
    "lib/libbz2.a",
)
"""The static libraries, relative to the install directory, that are linked into the armeabi-v7a Python's modules."""

ANDROID_PAGE_SIZE: int = 16384
"""The largest page size of Android devices, which every LOAD segment of a 64-bit library must be aligned to."""

ANDROID_16K_ARCHS: frozenset[str] = frozenset({"arm64_v8a", "x86_64"})
"""The Android ABIs that run on devices with 16 KB pages. 32-bit ABIs only run with 4 KB pages."""

ANDROID_API_LEVEL: int = 24
"""The lowest Android API level the build targets, which is what python.org's Android packages need."""


def check_load_alignment(readelf_output: str, minimum: int, name: str) -> None:
    """
    Raises PrebuiltError unless every LOAD segment in `readelf_output`, the output of `llvm-readelf -lW` for the
    library `name`, is aligned to at least `minimum` bytes, or if it lists no LOAD segment. Android devices with
    16 KB pages can't load a library with smaller alignment.
    """

    alignments = [int(m.group(1), 16) for m in re.finditer(r"^\s*LOAD\s.*\s(0x[0-9a-fA-F]+)\s*$", readelf_output, re.M)]

    if not alignments:
        raise PrebuiltError(f"Could not find the LOAD segments of {name}.")

    if min(alignments) < minimum:
        raise PrebuiltError(f"{name} has segments aligned to {min(alignments)} bytes, but {minimum} is required.")


# macOS ########################################################################


def pair_for_lipo(x86_files: Iterable[str], arm_files: Iterable[str]) -> list[str]:
    """
    Returns the sorted file names to merge into universal binaries, given the names in the two macOS slices. Raises
    PrebuiltError when the slices don't hold the same files, since the result would lack an architecture.
    """

    x86 = set(x86_files)
    arm = set(arm_files)

    if x86 != arm:
        raise PrebuiltError(
            f"The macOS slices differ: only in x86_64: {sorted(x86 - arm)}; only in arm64: {sorted(arm - x86)}."
        )

    return sorted(x86)


def parse_version(text: str) -> tuple[int, ...]:
    """Returns a dotted version such as "10.15" as a tuple of integers."""

    return tuple(int(i) for i in text.split("."))


def check_min_os(otool_output: str, limit: str, name: str) -> None:
    """
    Raises PrebuiltError when `otool_output`, the output of `llvm-otool -l` for the Mach-O file `name`, gives a
    minimum OS version above `limit` in any architecture, or gives none. Such a binary would not load on the oldest
    system Ren'Py supports.
    """

    # The field holding the minimum OS depends on the load command. Other commands have "version" fields too,
    # such as the version of the tool that built the file.
    fields = {"LC_BUILD_VERSION": "minos"}
    versions = []
    field = None

    for line in otool_output.splitlines():
        words = line.split()

        if len(words) != 2:
            continue

        if words[0] == "cmd":
            field = "version" if words[1].startswith("LC_VERSION_MIN_") else fields.get(words[1])
        elif words[0] == field and re.fullmatch(r"\d+(\.\d+)+", words[1]):
            versions.append(words[1])

    if not versions:
        raise PrebuiltError(f"Could not find the minimum OS version of {name}.")

    worst = max(versions, key=parse_version)

    if parse_version(worst) > parse_version(limit):
        raise PrebuiltError(f"{name} needs OS version {worst}, but Ren'Py supports {limit}.")


# Web ##########################################################################

WEB_ASYNC_MODES: tuple[str, ...] = ("jspi", "asyncify")
"""The ways the web runtime can yield to the browser. The first is the default."""


WEB_STAMP: str = "web-python.stamp"
"""The file in the web install directory that records the Python compiled there, including its --web-async mode."""

WEB_SOURCE_RECIPE: int = 1
"""The revision of the steps that compile Python for the web. Increase it when they change."""

WEB_DISABLED_MODULES: frozenset[str] = frozenset({"_remote_debugging", "_sqlite3"})
"""
The extension modules Python's build would compile for the web that Ren'Py does not ship. On the web the modules
are part of libpython, so each one left in is in every game's download.
"""


def web_configure_args(mode: str) -> list[str]:
    """
    Returns the configure arguments that build the interpreter for a --web-async mode. With Asyncify, every C
    function a yield passes through is rewritten so it can unwind and rewind, which is too slow and too large for
    the single function of the default interpreter loop; the tail-calling interpreter has one small function per
    bytecode instead. With JSPI the browser switches stacks, and the default loop is used.
    """

    check_web_async(mode)

    if mode == "asyncify":
        return ["--with-tail-call-interp"]

    return []


WEB_MODE_STAMP: str = "web-async.stamp"
"""The file in the web install directory that records the --web-async mode every web library there was compiled for."""

WEB_TOOLCHAIN_TASKS: frozenset[str] = frozenset({"emsdk-toolchain", "embuilder-toolchain"})
"""The web tasks, as "<function>-<module>", that install the compiler. Their output is the same in every mode."""


def web_compile_args(mode: str) -> list[str]:
    """
    Returns the arguments every web compile and link takes in a --web-async mode. Emscripten's default setjmp and
    C++ exception support calls back into wasm through JavaScript, and JSPI cannot switch stacks while a JavaScript
    frame is on the stack, so that mode uses WebAssembly's own exception handling for both. Objects compiled the
    two ways cannot be linked together.
    """

    check_web_async(mode)

    if mode == "jspi":
        return ["-fwasm-exceptions", "-sSUPPORT_LONGJMP=wasm"]

    return []


def web_python_args(mode: str) -> list[str]:
    """
    Returns the extra arguments Python itself is compiled with in a --web-async mode. Python's replacements for
    read and poll wait through the browser's JSPI when RENPY_EMSCRIPTEN_JSPI is defined (see the patch
    emscripten-jspi-syscalls.diff), which only works in a runtime linked for JSPI.
    """

    check_web_async(mode)

    if mode == "jspi":
        return ["-DRENPY_EMSCRIPTEN_JSPI"]

    return []


def web_python_inputs(mode: str, disabled: Iterable[str] = ()) -> list[str]:
    """
    Returns what, besides the source and the patches, decides how Python is compiled for the web: the mode with
    every argument it stands for, and the modules left out. It goes into the stamp, so a change to any of it
    compiles Python again.
    """

    rv = web_mode_stamp(mode).split() + web_configure_args(mode) + web_python_args(mode)

    return rv + ["without-" + i for i in sorted(disabled)]


def needs_source_build(stamp_text: str | None, expected: str, completed: bool) -> bool:
    """
    Returns whether a Python compiled from source must be compiled again: when the stamp of the installed one,
    `stamp_text` (None when there is none), is not `expected`, or when the task's completion marker is gone
    (`completed` is false), as after `rebuild`, `clean --platform`, or a change of the web mode.
    """

    return (not completed) or stamp_text != expected


def web_exception_args(mode: str) -> list[str]:
    """
    Returns the arguments that enable C++ exceptions in a --web-async mode, for the libraries that throw them and
    for the final link. Other code is compiled without them in the asyncify mode, where they cost size and speed.
    """

    check_web_async(mode)

    if mode == "jspi":
        return ["-fwasm-exceptions"]

    return ["-fexceptions"]


def web_mode_stamp(mode: str) -> str:
    """
    Returns the text of the stamp that records that the web libraries are compiled for `mode`.
    """

    return " ".join([check_web_async(mode)] + web_compile_args(mode)) + "\n"


def web_markers_to_invalidate(stamp_text: str | None, mode: str, marker_names: Iterable[str]) -> list[str]:
    """
    Returns the names, among the completion markers `marker_names` of tmp/complete, of the web tasks to run again
    before building for `mode`. `stamp_text` is the content of the mode stamp, or None when there is none, as in
    a tree built before the stamp existed. When it does not match `mode`, every web task but the compiler's is
    returned, since each library is compiled differently for each mode.
    """

    if stamp_text == web_mode_stamp(mode):
        return []

    rv = []

    for name in marker_names:
        task, _, scope = name.rpartition(".")

        if scope in ("web", "web-wasm") and task not in WEB_TOOLCHAIN_TASKS:
            rv.append(name)

    return sorted(rv)


def reset_web_mode(stamp: Path, complete: Path, mode: str) -> list[str]:
    """
    Makes every web library build again when the stamp file `stamp` does not record `mode`, by removing the
    completion markers `web_markers_to_invalidate` names from the directory `complete`. Returns the names removed.
    The stamp is removed before the markers and written after them, so a run interrupted partway starts over.
    """

    check_web_async(mode)

    stamp_text = stamp.read_text() if stamp.is_file() else None
    names = [i.name for i in complete.iterdir()] if complete.is_dir() else []

    if stamp_text == web_mode_stamp(mode):
        return []

    stale = web_markers_to_invalidate(stamp_text, mode, names)

    stamp.unlink(missing_ok=True)

    for name in stale:
        (complete / name).unlink()

    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(web_mode_stamp(mode))

    return stale


WEB_ASYNC_PLACEHOLDER: str = "@WEB_ASYNC@"
"""The text in runtime/web/renpy-pre.js that the build replaces with the --web-async mode."""


def fill_web_async(script: str, mode: str) -> str:
    """
    Returns the text of renpy-pre.js for a runtime built in `mode`, which the page uses to tell whether the
    browser can run it. Raises PrebuiltError when `script` does not have the placeholder exactly once, since the
    page would then skip that check.
    """

    check_web_async(mode)

    if script.count(WEB_ASYNC_PLACEHOLDER) != 1:
        raise PrebuiltError(f"renpy-pre.js must contain {WEB_ASYNC_PLACEHOLDER} exactly once.")

    return script.replace(WEB_ASYNC_PLACEHOLDER, mode)


WEB_ASYNCIFY_FUNCTIONS: tuple[str, ...] = (
    # Starting the interpreter and running code.
    "main",
    "run_mod",
    "run_eval_code_obj",
    "_PyRun_AnyFile",
    "_PyRun_SimpleFile",
    "_PyRun_String",
    "pymain_run_module",
    "PyEval_EvalCode",
    "builtin_exec",
    "builtin_eval",
    # The interpreter loop, and the function of each instruction that the patched tail-calling interpreter has.
    "_PyEval_EvalFrameDefault",
    "_PyEval_Vector",
    "_TAIL_CALL_*",
    # Calls the instructions make.
    "_Py_VectorCall_StackRefSteal",
    "_Py_VectorCallInstrumentation_StackRefSteal",
    # Calls from C.
    "PyObject_Call",
    "PyObject_CallFunction",
    "PyObject_CallFunctionObjArgs",
    "PyObject_CallMethod",
    "PyObject_CallMethodObjArgs",
    "PyObject_CallNoArgs",
    "PyObject_CallObject",
    "PyObject_CallOneArg",
    "PyObject_Vectorcall",
    "PyVectorcall_Call",
    "PyObject_VectorcallDict",
    "PyObject_VectorcallMethod",
    "_PyFunction_Vectorcall",
    "_PyObject_Call",
    "_PyObject_CallMethod",
    "_PyObject_CallNoArgsTstate",
    "_PyObject_VectorcallDictTstate",
    "_PyObject_VectorcallPrepend",
    "_PyObject_CallFunctionVa",
    "_PyObject_Call_Prepend",
    "_PyObject_MakeTpCall",
    "_PyVectorcall_Call",
    "object_vacall",
    # The kinds of callable.
    "cfunction_vectorcall_FASTCALL_KEYWORDS",
    "cfunction_vectorcall_O",
    "method_vectorcall",
    "partial_vectorcall",
    "slot_tp_call",
    "slot_tp_init",
    "type_call",
    # Cython emits this helper once per module; the linker keeps some copies under a numbered name.
    "__Pyx_CyFunction_Vectorcall_FASTCALL_KEYWORDS*",
    # Imports.
    "PyImport_Import",
    "PyImport_ImportModule",
    "PyImport_ImportModuleLevelObject",
    "_PyEval_ImportName",
    "_PyEval_ImportNameWithImport",
    "_PyEval_ImportFrom",
    "builtin___import__",
    "import_find_and_load_with_name",
    # Generators.
    "gen_close",
    "gen_close_iter",
    "gen_iternext",
    "gen_send",
    "gen_send_ex",
    "gen_throw",
    "_gen_throw",
    # emscripten.sleep, where the game yields.
    "__pyx_pw_10emscripten_19sleep",
)
"""
The C functions that can be on the stack when the web runtime yields to the browser in the asyncify mode, where
only these are rewritten so they can unwind and rewind. A yield with any other function on the stack either ends
the game with "RuntimeError: unreachable" (the function to add is then in the browser console's stack trace, by
its index in renpy/web/index.html.symbols) or silently continues with wrong state, so a missing function does not
always show itself. Names may contain "*" wildcards.
"""


def web_asyncify_only(functions: Iterable[str] = WEB_ASYNCIFY_FUNCTIONS) -> list[str]:
    """
    Returns the names to give Asyncify for `functions`: each name, and the name binaryen's function pointer cast
    emulation gives the copy of the function that is called through a pointer. Which of the two a function ends
    up with depends on how it is called, and the link warns about the one that does not exist.
    """

    names = list(dict.fromkeys(functions))

    return names + ["byn$fpcast-emu$" + i for i in names]


def web_link_args(mode: str, asyncify_only: Iterable[str]) -> list[str]:
    """
    Returns the emscripten link arguments that let the web runtime yield to the browser in a --web-async mode.
    `asyncify_only` lists the functions a yield can pass through, which is all that Asyncify rewrites.
    """

    check_web_async(mode)

    if mode == "asyncify":
        names = ",".join(f"'{i}'" for i in asyncify_only)

        return ["-sASYNCIFY=1", "-sASYNCIFY_STACK_SIZE=65535", f"-sASYNCIFY_ONLY=[{names}]"]

    return ["-sJSPI=1"]


def check_web_async(mode: str) -> str:
    """Returns `mode` if it is a way the web runtime can yield to the browser, and raises PrebuiltError if not."""

    if mode not in WEB_ASYNC_MODES:
        raise PrebuiltError(f"Unknown --web-async mode {mode!r}. Use one of: {', '.join(WEB_ASYNC_MODES)}.")

    return mode
