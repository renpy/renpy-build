import os
import shutil
from pathlib import Path
import subprocess

import jinja2

from collections.abc import Callable, Iterable
from typing import Any, Literal, overload


class Context:
    """
    The Context class represents a context in which actions occur. It contains
    fields that have some information about the build easily accessible,
    stores information about the environment commands will be run in, and
    has actions that can be run by tasks.
    """

    # The platform. One of "linux", "windows", "mac", "android", "ios", or "web".
    platform: str

    # The architecture. Varies based on the platform.
    arch: str

    # The root directory of the build.
    root: Path

    # The arguments passed to the build by argparse.
    args: Any

    # Maps containing the environment and non-environment variables. Environment
    # variables are passed to subprocesses, while non-environment variables are
    # only used for expansion.
    environ: dict[str, str]
    variables: dict[str, str]

    # The local temporary directory.
    tmp: Path

    # The kind of task.
    kind: str

    # The name of the function that the task is defined in.
    task: str

    # The name of the module that the task is defined in.
    name: str

    # A unique name for this the task being executed.
    task_name: str

    # The name of the directory the task will run in.
    dir_name: str

    # The path to the directory builds will be placed in.
    build: Path

    # The current directory the task will run in.
    cwd: Path

    # The place to install to.
    install: Path

    # More paths.
    renpy: Path

    def __init__(self, platform: str, arch: str, root: Path, args: Any):

        self.platform = platform
        self.arch = arch
        self.root = root
        self.args = args

        self.environ = dict(os.environ)
        self.variables = {}

        # The local temporary directory.
        self.tmp = self.root / os.environ.get("RENPY_BUILD_TMP", "tmp")

        self.var("tmp", self.tmp)

        self.var("platform", platform)
        self.var("arch", arch)
        self.var("root", root)

        # Paths relative to root.
        self.var("runtime", self.root / "runtime")
        self.var("source", self.root / "source")
        self.var("tars", self.root / "tars")
        self.var("patches", self.root / "patches")
        self.var("prebuilt", self.root / "prebuilt")

        # Paths to subprojects.
        self.renpy = self.root / "renpy"
        self.var("renpy", self.renpy)

        self.var("rapt", "{{ renpy }}/rapt")

        if "arm" in self.arch:
            jni_arch = self.arch.replace("_", "-")
        else:
            jni_arch = self.arch

        self.var("jni_arch", jni_arch)
        self.var("jniLibs", "{{ rapt }}/prototype/renpyandroid/src/main/jniLibs/{{ jni_arch }}")

        self.var("jni_unstripped", "{{ rapt }}/symbols/{{ jni_arch }}")

        self.var("renios", "{{ renpy }}/renios")

        # Python specific storage.
        self.var("pytmp", self.tmp / "py")

    def set_names(self, kind: str, task: str, name: str):
        """
        This is used to past the task-specific names into the context.
        """

        self.kind = kind
        self.task = task
        self.name = name

        # These store the task_name and dir_name, as computed by Task.context.
        self.task_name = ""
        self.dir_name = ""

        # The path to binaries common to all builds.
        host = self.tmp / "host"
        self.var("host", host)

        if self.platform == "android":
            cross = self.tmp / f"cross.{self.platform}"
        else:
            cross = self.tmp / f"cross.{self.platform}-{self.arch}"

        # The path to the cross compiler.
        self.var("cross", cross)

        if kind == "host":
            self.dir_name = f"{self.name}.host"
        elif kind == "cross":
            self.dir_name = f"{self.name}.cross-{self.platform}-{self.arch}"
        elif kind == "platform":
            self.dir_name = f"{self.name}.{self.platform}"
        elif kind == "arch":
            self.dir_name = f"{self.name}.{self.platform}-{self.arch}"

        self.task_name = f"{self.task}-{self.dir_name}"

        build = self.tmp / "build" / self.dir_name
        build.mkdir(parents=True, exist_ok=True)

        # The build directory.
        self.build = build
        self.cwd = build
        self.var("build", build)

        if kind == "host":
            install = host
        elif kind == "cross":
            install = cross
        else:
            install = self.tmp / f"install.{self.platform}-{self.arch}"

        install.mkdir(parents=True, exist_ok=True)

        # The place to install files.
        self.install = install
        self.var("install", install)

        # The path to a version of Python compiled for the host.
        self.var("hostpython", "{{ host }}/bin/python3")

        # Final installation paths.
        if self.platform == "web":
            self.var("dist", self.install / "dist")
        else:
            self.var("dist", self.renpy)

        self.var("distlib", "{{dist}}/lib")

        # renpy/lib/py3-linux-x86_64 and friends. ({{dist}}/lib/py-platform-arch)
        if self.platform == "mac":
            self.var("dlpa", "{{distlib}}/py3-mac-universal")
        else:
            self.var("dlpa", "{{distlib}}/py3-{{ platform }}-{{ arch }}")

        from .run import build_environment

        build_environment(self)

    def expand(self, s: str, **kwargs) -> str:
        """
        Expands `s` as a jinja template.
        """

        template = jinja2.Template(s)

        variables = {}
        variables.update(self.environ)
        variables.update(self.variables)
        variables.update({"c": self})
        variables.update(kwargs)

        return template.render(**variables)

    def generate(self, src: str, dest: str, **kwargs):
        """
        Loads in `src`, a template file, substitutes in ``kwargs`` and all
        the other variables that are defined, and writes it out into ``dest``.
        """

        template = self.path(src).read_text()
        text = self.expand(template, **kwargs)

        if not text.endswith("\n"):
            text = text + "\n"

        self.path(dest).write_text(text)

    def generate_text(self, template, dest, **kwargs):
        """
        This uses `template` as a template, and writes it out to `dest`,
        substituting in ``kwargs`` and all the other variables that are defined.
        """

        text = self.expand(template, **kwargs)

        if not text.endswith("\n"):
            text = text + "\n"

        self.path(dest).write_text(text)

    def env(self, variable: str, value: str | Path):
        """
        Adds environment variable `variable` with `value`.
        """

        self.environ[variable] = self.expand(str(value))

    def var(self, variable: str, value: str | Path, expand=True):
        """
        Adds a non-environment `variable` with `value`.
        """

        if expand:
            self.variables[variable] = self.expand(str(value))
        else:
            self.variables[variable] = str(value)

    def get(self, variable: str) -> str:
        """
        Returns the value of `variable`.
        """

        if variable in self.variables:
            return self.variables[variable]

        raise Exception(f"Unknown variable {variable!r}.")

    def chdir(self, d: str):
        """
        Changes the directory to `d`.
        """

        self.cwd = self.cwd / self.expand(d)

    @overload
    def run(self, command: str, *, capture: Literal[True], **kwargs: Any) -> str: ...
    @overload
    def run(
        self,
        command: str,
        verbose: bool = False,
        quiet: bool = False,
        capture: Literal[False] = False,
        **kwargs: Any,
    ) -> None: ...

    def run(
        self,
        command: str,
        verbose: bool = False,
        quiet: bool = False,
        capture: bool = False,
        **kwargs: Any,
    ):
        """
        Runs `command`, and checks that the result is 0.

        `command`
            Is a string that is interpreted as a jinja2 template. The environment
            variables created with environ and the variables created with var
            are available for substitution into the template.

            Once substitution has occured, the command is split using shlex.split,
            and then is run using popen.
        """

        command = self.expand(command, **kwargs)

        from .run import run

        return run(command, self, verbose, quiet, capture)

    def run_group(self):
        """
        Creates a run_group. This is a context manager with a run method,
        that allows multiple commands to be run in parallel.
        """

        from .run import RunGroup

        return RunGroup(self)

    def clean(self, d: str = "{{build}}"):
        """
        Empties the named directory.
        """

        d = self.expand(d)
        if not d:
            raise Exception("Not deleting empty-string directory.")

        p = self.path(d)
        if p.is_dir():
            shutil.rmtree(d)

        p.mkdir(exist_ok=True, parents=True)

    def path(self, p: str) -> Path:
        """
        Returns a path object for `p`.
        """

        return self.cwd / self.expand(p)

    def patch(self, fn: str, p: int = 1):
        """
        Applies the patch in `fn`.

        `p`
            The -p argument to patch. Defaults to 1.
        """

        fpath = self.path("{{ patches }}") / self.expand(fn)

        with open(fpath, "rb") as f:
            patch = f.read()

        subprocess.run(["patch", f"-p{p}"], input=patch, cwd=self.cwd, check=True)

    def patchdir(self, dn: str):
        """
        Applies all the patches in `dn`.
        """

        dpath = self.path("{{ patches }}") / self.expand(dn)

        patches = list(dpath.glob("*.diff")) + list(dpath.glob("*.patch"))
        patches.sort()

        for fn in patches:
            print("Applying", fn.name)

            with open(fn, "rb") as f:
                patch = f.read()

            subprocess.run(["patch", "-p1"], input=patch, cwd=self.cwd, check=True)

    def copy(self, src: str, dst: str):
        """
        Copies `src` to `dst`.
        """

        shutil.copy(self.path(src), self.path(dst))

    def include(self, path: str):
        """
        Adds an include to the C compiler include path.
        """

        if self.kind == "host":
            return

        if self.kind == "cross":
            return

        if self.path(path).exists():
            self.env("CFLAGS", "{{ CFLAGS }} -I" + path)
            self.env("CXXFLAGS", "{{ CXXFLAGS }} -I" + path)

    def copytree(
        self,
        src: str,
        dst: str,
        *,
        symlinks: bool = False,
        ignore_dangling_symlinks: bool = True,
    ):
        """
        Copies the directory `src` to `dst`. If `dst` exists, it is removed.
        """

        self.rmtree(dst)

        src_path = self.path(src)
        dst_path = self.path(dst)

        if src_path.is_symlink():
            src_path = src_path.readlink()

        shutil.copytree(
            src_path,
            dst_path,
            symlinks=symlinks,
            ignore_dangling_symlinks=ignore_dangling_symlinks,
        )

    def rmtree(self, d: str):
        """
        Removes the directory `d`.
        """

        dpath = self.path(d)

        if dpath.is_symlink():
            dpath.unlink()
        elif dpath.exists():
            shutil.rmtree(dpath)

    def unlink(self, fn: str):
        """
        Removes the file `fn`.
        """

        fnpath = self.path(fn)
        if fnpath.exists():
            fnpath.unlink()

    def symlink(self, src: str, dst: str):
        """
        Creates a symlink from `src` to `dst`.
        """

        srcpath = self.path(src)
        dstpath = self.path(dst)

        dstpath.symlink_to(srcpath)

    def compile(self, src: str | Path):
        """
        Compiles py files to pyc files, and elides the build path.
        """

        src = self.expand(str(src))
        dst = self.expand("lib/{{ pythonver }}")

        command = "{{ hostpython }} -m compileall {{ flags }} {{ src }}"
        flags = f"-d {dst} -fq --invalidation-mode unchecked-hash"

        if src.endswith(".py"):
            flags = f"-b {flags}"

        self.run(command, flags=flags, src=src)

    def download(self, url: str, fn: str, sha256: str | None = None):
        """
        Downloads `url` to tmp/tars/`fn`, unless that file exists. If `sha256` is given, the file must have that
        digest, whether it was just downloaded or was already there. Exits the build if the download fails or
        the digest is wrong.
        """

        from . import prebuilt

        url = self.expand(url)
        fn = self.expand(fn)

        dest = self.path("{{ tmp }}/tars") / fn

        try:
            prebuilt.fetch(url, dest, sha256)
        except prebuilt.PrebuiltError as e:
            raise SystemExit(f"{self.task_name}: {e}")

    def unpack_prebuilt(
        self,
        target: str,
        dest: str | Path,
        wanted: Iterable[str] = (),
        on_change: Callable[[], None] | None = None,
    ) -> bool:
        """
        Makes sure the directory `dest` holds the unpacked prebuilt Python archive for `target`, a key of
        prebuilt.ARCHIVES, downloading it if needed. `wanted` is the selection of extension modules the caller
        will take from it; it is part of what makes the unpacked files current.

        Returns True if the archive was unpacked, and False if `dest` was already current. `on_change`, if given,
        is called after unpacking, to discard whatever was built from the previous contents. `dest` is deleted
        before unpacking and its stamp file, `dest`/python-prebuilt.stamp, is written last, after `on_change`,
        so an unpack that was interrupted anywhere is redone in full.
        """

        from . import prebuilt

        record = prebuilt.ARCHIVES[target]
        destpath = self.path(str(dest))
        stamp = destpath / "python-prebuilt.stamp"
        wanted = list(wanted)

        try:
            prebuilt.check_versions(prebuilt.ARCHIVES.values())
        except prebuilt.PrebuiltError as e:
            raise SystemExit(f"{self.task_name}: {e}")

        if not prebuilt.needs_unpack(prebuilt.read_stamp(stamp), record, wanted):
            return False

        self.download(record.url, record.filename, record.sha256)

        stamp.unlink(missing_ok=True)

        if destpath.exists():
            shutil.rmtree(destpath)

        destpath.mkdir(parents=True)

        self.run("tar xaf {{ tmp }}/tars/{{ filename }} -C {{ destpath }}", filename=record.filename, destpath=destpath)

        if on_change is not None:
            on_change()

        stamp.write_text(prebuilt.stamp_for(record, wanted))
        return True

    def clone(
        self,
        url: str,
        options: str = "",
        *,
        directory: str = "",
        minimal: bool = True,
        submodules: bool = False,
    ):
        """
        Clones the repository at `url` into the current directory.

        `options`
            Options to pass to git clone.

        `directory`
            The directory to clone into.

        `minimal`
            If true, automatically applies options to minimize download size.

        `submodules`
            If true, also clones submodules recursively.
        """

        url = self.expand(url)
        options = self.expand(options)
        directory = self.expand(directory)

        if minimal:
            options = f"--depth 1 --no-tags --single-branch --shallow-submodules {options}"

        if submodules:
            options = f"--recurse-submodules {options}"

        # In devcontainer on Windows VS Code uses CRLF endings and this breaks
        # a lot of Linux assumptions.
        options = f"{options} --config core.autocrlf=false --config core.eol=lf"

        self.run(f"git clone {options} {url} {directory}")
