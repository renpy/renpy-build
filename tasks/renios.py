import os
import re
import shutil
import subprocess
import zipfile

from renpybuild import prebuilt as prebuilt_python
from renpybuild.context import Context
from renpybuild.task import task


@task(kind="host")
def download(c: Context):
    url = "https://github.com/mikr/xcodeprojer/archive/refs/heads/master.zip"
    dest = c.expand("xcodeprojer-master.zip")

    c.download(url, dest)


@task(kind="host")
def unpack(c: Context):
    c.clean("{{ tmp }}/source/xcodeprojer-master")

    with zipfile.ZipFile(c.path("{{ tmp }}/tars/xcodeprojer-master.zip")) as zf:
        zf.extractall(c.path("{{ tmp }}/source"))


@task(kind="host", always=True)
def copytree(c: Context):
    # This task runs on every build, including ones that don't include iOS and so won't
    # recreate the prebuilt libraries and frameworks. Keep them outside of renios while it's replaced.
    # They are kept beside renios, on its filesystem, so that each move is one rename and an interrupted build
    # leaves a directory either in place or wholly saved. A saved directory found at the start is from such a
    # build, and is the complete copy.
    kept = [
        (c.path("{{ renios }}/prototype/prebuilt"), c.path("{{ renios }}").with_name("renios-prebuilt.saved")),
        (c.path("{{ renios }}/prototype/Frameworks"), c.path("{{ renios }}").with_name("renios-frameworks.saved")),
    ]

    # Builds made before the directories were kept beside renios saved the libraries in tmp. If such a build was
    # interrupted, that is the only copy, so it becomes the saved one.
    legacy = c.path("{{ tmp }}/renios-prebuilt")

    if legacy.exists():
        if kept[0][0].exists() or kept[0][1].exists():
            shutil.rmtree(legacy)
        else:
            shutil.move(legacy, kept[0][1])

    for directory, saved in kept:
        prebuilt_python.save_directory(directory, saved)

    c.copytree("{{ root }}/renios", "{{ renios }}")

    c.copy("{{ tmp }}/source/xcodeprojer-master/xcodeprojer.py", "{{ renios }}/buildlib/xcodeprojer.py")

    c.rmtree("{{ renios }}/prototype/prebuilt")
    c.rmtree("{{ renios }}/prototype/base")
    c.rmtree("{{ renios }}/prototype/prototype.xcodeproj/project.xcworkspace")
    c.rmtree("{{ renios }}/prototype/prototype.xcodeproj/xcshareddata")
    c.rmtree("{{ renios }}/prototype/prototype.xcodeproj/xcuserdata")

    c.run("""find {{ renios }}/prototype/ -name ._* -delete""")

    for directory, saved in kept:
        prebuilt_python.restore_directory(directory, saved)


def check_sdk(c: Context, name, paths):

    for d in paths:
        fn = d / name

        p = subprocess.run([c.expand("{{ otool }}"), "-l", f"{fn}"], capture_output=True)

        obj = None

        for l in p.stdout.decode("utf-8").split("\n"):
            if re.match(r".*\.a\(.*\)", l):
                if obj is not None and not ("asm" in obj):
                    raise Exception(f"{obj} does not have a minos defined, in {fn}")

                obj = l

            if "minos" in l:
                obj = None


def lipo(c: Context, namefilter):

    paths = [
        c.path("{{ tmp }}/install.ios-arm64/lib"),
    ]

    c.run("install -d {{ renios }}/prototype/prebuilt/release")

    for i in paths[0].glob("*.a"):
        if i.is_symlink():
            continue

        i = i.name

        if not namefilter(i):
            continue

        check_sdk(c, i, paths)

        print("(Release) Lipo and strip:", i)

        c.var("i", i)
        c.run(
            """
        {{ lipo }}
        -create
        -segalign arm64 8
{% for p in paths %}
        {{ p }}/{{ i }}
{% endfor %}
        -output {{ renios }}/prototype/prebuilt/release/{{ i }}
        """,
            paths=paths,
        )

        os.chmod(c.path("{{ renios }}/prototype/prebuilt/release/{{ i }}"), 0o755)

    # debug.

    paths = [
        c.path("{{ tmp }}/install.ios-sim-x86_64/lib"),
        c.path("{{ tmp }}/install.ios-sim-arm64/lib"),
    ]

    c.run("install -d {{ renios }}/prototype/prebuilt/debug")

    for i in paths[0].glob("*.a"):
        if i.is_symlink():
            continue

        i = i.name

        if not namefilter(i):
            continue

        check_sdk(c, i, paths)

        print("(Debug) Lipo and strip:", i)

        c.var("i", i)
        c.run(
            """
        {{ lipo }}
        -create
        -segalign arm64 8
        -segalign x86_64 8
{% for p in paths %}
        {{ p }}/{{ i }}
{% endfor %}
        -output {{ renios }}/prototype/prebuilt/debug/{{ i }}
        """,
            paths=paths,
        )

        os.chmod(c.path("{{ renios }}/prototype/prebuilt/debug/{{ i }}"), 0o755)


@task(kind="platform", platforms="ios", always=True)
def lipo_all(c: Context):
    # Every architecture must have been compiled against the current Python, or the merged libraries would mix
    # Python versions.
    for arch in prebuilt_python.IOS_SLICES:
        stamp = prebuilt_python.read_stamp(c.path("{{ tmp }}/install.ios-" + arch) / prebuilt_python.IOS_SLICE_STAMP)

        if prebuilt_python.needs_unpack(stamp, prebuilt_python.ARCHIVES["ios"], prebuilt_python.IOS_EXTENSIONS):
            raise SystemExit(
                f"{c.task_name}: ios-{arch} has not been built against the current Python. "
                "Build every iOS architecture."
            )

    # Start empty, so libraries that are no longer built don't linger.
    c.rmtree("{{ renios }}/prototype/prebuilt")

    def namefilter(i):
        # Python is the embedded Python.framework. An older build may have left its static library here.
        return not i.startswith("libpython")

    lipo(c, namefilter)

    check_python_symbols(c)


def check_python_symbols(c: Context):
    """
    Stops the build if the merged static libraries need a Python symbol that neither they nor the Python.framework
    of the matching platform provide, for any architecture. Nothing links these libraries before Xcode does.
    """

    def list_symbols(arch: str, files: list, *options: str) -> set[str]:
        """Returns the symbols llvm-nm reports with `options` for the `arch` part of each of `files`."""

        symbols: set[str] = set()

        for fn in files:
            p = subprocess.run(
                [*c.expand("{{ NM }}").split(), "--format=just-symbols", f"--arch={arch}", *options, str(fn)],
                capture_output=True,
                text=True,
            )

            if p.returncode:
                raise SystemExit(f"{c.task_name}: llvm-nm failed on {fn}: {p.stderr.strip()}")

            symbols |= prebuilt_python.parse_nm_symbols(p.stdout)

        return symbols

    frameworks = c.path("{{ renios }}/prototype/Frameworks/Python.xcframework")

    for directory, arch_name, arch in (
        ("release", "arm64", "arm64"),
        ("debug", "sim-arm64", "arm64"),
        ("debug", "sim-x86_64", "x86_64"),
    ):
        libraries = sorted(c.path("{{ renios }}/prototype/prebuilt").joinpath(directory).glob("*.a"))
        python = frameworks / prebuilt_python.IOS_SLICES[arch_name].slice / "Python.framework" / "Python"

        undefined = list_symbols(arch, libraries, "--undefined-only")
        defined = list_symbols(arch, [*libraries, python], "--defined-only", "--extern-only")

        if not undefined or not defined:
            raise SystemExit(f"{c.task_name}: llvm-nm found no symbols for ios-{arch_name}.")

        missing = prebuilt_python.unresolved_python_symbols(undefined, defined)

        if missing:
            raise SystemExit(
                f"{c.task_name}: Python.framework for ios-{arch_name} does not export these symbols Ren'Py needs: "
                + ", ".join(missing)
            )


@task(kind="platform", platforms="ios", always=True)
def unpack_metalangle(c: Context):
    # Python.xcframework is in the same directory, so only this framework is replaced.
    c.run("install -d {{ renios }}/prototype/Frameworks")
    c.rmtree("{{ renios }}/prototype/Frameworks/MetalANGLE.xcframework")
    c.chdir("{{ renios }}/prototype/Frameworks")

    c.run("tar xaf {{ source }}/MetalANGLE.xcframework.tar.gz")
