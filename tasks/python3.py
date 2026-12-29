from renpybuild import prebuilt as prebuilt_python
from renpybuild.context import Context
from renpybuild.task import task, annotator

import shutil
import tomllib
import hashlib
from pathlib import Path

@annotator
def annotate(c: Context):
    try:
        prebuilt_python.require_migrated(c.platform)
    except prebuilt_python.PrebuiltError as e:
        raise SystemExit(str(e))

    c.var("pythonver", prebuilt_python.PYTHON_VER)
    c.var("pycver", prebuilt_python.PYC_VER)

    c.include("{{ install }}/include/{{ pythonver }}")


def invalidate_python_dependents(c: Context, target: str):
    """
    Removes the completion markers of the tasks that were built against the previous Python of `target`, so
    that they run again.
    """

    complete = c.path("{{ tmp }}/complete")

    if not complete.is_dir():
        return

    for name in prebuilt_python.markers_to_invalidate(target, [i.name for i in complete.iterdir()]):
        (complete / name).unlink()


def install_files(directory: Path, files: dict[str, Path]):
    """
    Makes `directory` hold the Python distribution files in `files`, which maps the name to install each file
    under to its source. Files left there by an earlier build's Python are removed; other files are kept.
    """

    directory.mkdir(parents=True, exist_ok=True)

    for name in prebuilt_python.stale_files([i.name for i in directory.iterdir()], files):
        (directory / name).unlink()

    for name, source in files.items():
        # Replace by rename, never by overwriting: a running Ren'Py may have the old file mapped.
        partial = directory / (name + prebuilt_python.INSTALL_SUFFIX)
        shutil.copy2(source, partial)
        partial.replace(directory / name)


@task(kind="arch", platforms="linux,windows,mac,android", always=True)
def prebuilt(c: Context):
    """
    Provides the Python for this target (a prebuilt archive, or on Android's armeabi-v7a a build from source with
    the same layout) and puts what Ren'Py builds against and ships in {{ install }}: the headers in
    include/{{ pythonver }}, the library to link against in lib, and the files to ship beside Ren'Py's own
    binaries (the shared libpython, the libraries it loads and the selected extension modules) in pydist, under
    the names they are installed with.
    """

    target = f"{c.platform}-{c.arch}"
    wanted = prebuilt_python.WANTED_EXTENSIONS[target]
    layout = prebuilt_python.layout_for(c.platform, c.arch)
    unpacked = c.path("{{ tmp }}/prebuilt/" + target)

    if prebuilt_python.builds_python_from_source(c.platform, c.arch):
        build_android_from_source(c, target, unpacked, wanted)
    else:
        c.unpack_prebuilt(target, unpacked, wanted, on_change=lambda: invalidate_python_dependents(c, target))

    python = unpacked / layout.root
    extensions = python / layout.extensions

    try:
        modules = prebuilt_python.select_extensions([i.name for i in extensions.iterdir()], wanted)
    except prebuilt_python.PrebuiltError as e:
        raise SystemExit(f"{c.task_name}: {e}")

    files = {name: extensions / name for name in modules}

    for library in layout.libraries:
        files[Path(library).name] = python / library

    link = Path(layout.link).name

    if c.platform == "mac":
        check_mac_min_os(c, files)

    if c.platform == "android":
        if c.arch in prebuilt_python.ANDROID_16K_ARCHS:
            check_android_alignment(c, files)

        # Android only extracts files named lib*.so from an APK, so the extension modules are renamed.
        try:
            names = prebuilt_python.android_install_names(files)
        except prebuilt_python.PrebuiltError as e:
            raise SystemExit(f"{c.task_name}: {e}")

        files = {names[name]: path for name, path in files.items()}
        link = names[link]

    # These directories are rebuilt on every run, so they always match what is unpacked.
    c.copytree(str(python / layout.include), "{{ install }}/include/{{ pythonver }}")

    # On macOS, the record that this architecture is ready to merge goes before its Python files are replaced.
    # link_mac writes it again.
    (c.path("{{ install }}/mac") / prebuilt_python.MAC_SLICE_STAMP).unlink(missing_ok=True)

    c.rmtree("{{ install }}/pydist")
    install_files(c.path("{{ install }}/pydist"), files)

    # What -l{{ pythonver }}, or on Windows the import library's path, finds when linking.
    c.run("install -d {{ install }}/lib")

    if link in files:
        c.run("ln -sfn ../pydist/{{ link }} {{ install }}/lib/{{ link_as }}", link=link, link_as=layout.link_as)
    else:
        c.copy(str(python / layout.link), "{{ install }}/lib/" + layout.link_as)


def build_android_from_source(c: Context, target: str, dest: Path, wanted: frozenset[str]):
    """
    Compiles Python for an Android ABI that python.org publishes no package for, and installs it in `dest`/prefix
    with the layout of those packages. OpenSSL, libffi, xz and bzip2 are Ren'Py's static builds, linked into the
    extension modules that use them; zlib is Android's own libz.so.

    This only runs when `dest` doesn't hold what would be built now: its stamp, which also records the revision
    of these steps and the digests of those static libraries, is removed first and written last, so an
    interrupted build is started again from an empty build directory.
    """

    record = prebuilt_python.ARCHIVES["source"]
    stamp = dest / "python-prebuilt.stamp"

    try:
        prebuilt_python.check_versions(prebuilt_python.ARCHIVES.values())
    except prebuilt_python.PrebuiltError as e:
        raise SystemExit(f"{c.task_name}: {e}")

    inputs = {i: prebuilt_python.hash_file(c.path("{{ install }}") / i) for i in prebuilt_python.ANDROID_SOURCE_INPUTS}
    expected = prebuilt_python.source_build_stamp(record, wanted, prebuilt_python.ANDROID_SOURCE_RECIPE, inputs)

    if prebuilt_python.read_stamp(stamp) == expected:
        return

    c.download(record.url, record.filename, record.sha256)

    stamp.unlink(missing_ok=True)

    if dest.exists():
        shutil.rmtree(dest)

    c.clean()
    c.run("tar xaf {{ tmp }}/tars/{{ filename }}", filename=record.filename)
    c.chdir("Python-" + prebuilt_python.PYTHON_VERSION)

    with open(c.path("config.site"), "w") as f:
        f.write("ac_cv_file__dev_ptmx=no\n")
        f.write("ac_cv_file__dev_ptc=no\n")

    c.env("CONFIG_SITE", "config.site")

    # As Platforms/Android/android-env.sh in the Python source does for this ABI.
    c.env("CFLAGS", "{{ CFLAGS }} -march=armv7-a -mthumb")
    c.env("LDFLAGS", "{{ LDFLAGS }} -Wl,--build-id=sha1 -Wl,--no-undefined -lm")

    # The static OpenSSL refers to its own global symbols with relocations that 32-bit ARM only allows in a
    # shared library when those references are bound inside it.
    c.env("LDFLAGS", "{{ LDFLAGS }} -Wl,-Bsymbolic")

    c.run("""
        {{configure}} --host=arm-linux-androideabi --build=x86_64-pc-linux-gnu
        --prefix="{{ prefix }}"
        --enable-shared
        --without-static-libpython
        --enable-ipv6
        --disable-test-modules
        --with-build-python={{host}}/bin/python3
        --with-openssl={{ install }}
        --without-ensurepip
        """, prefix=dest / "prefix")

    c.run("""{{ make }}""")
    c.run("""{{ make }} install""")

    invalidate_python_dependents(c, target)
    stamp.write_text(expected)


def check_android_alignment(c: Context, files: dict[str, Path]):
    """
    Stops the build if one of `files`, the libraries to ship for this ABI, could not be loaded on a device with
    16 KB pages.
    """

    for name, path in sorted(files.items()):
        output = c.run("{{ READELF }} -lW {{ path }}", path=path, capture=True)

        try:
            prebuilt_python.check_load_alignment(output, prebuilt_python.ANDROID_PAGE_SIZE, name)
        except prebuilt_python.PrebuiltError as e:
            raise SystemExit(f"{c.task_name}: {e}")


def check_mac_min_os(c: Context, files: dict[str, Path]):
    """
    Stops the build if one of `files`, the Mach-O files to ship for this architecture, needs a newer macOS than
    Ren'Py supports on it.
    """

    limit = prebuilt_python.MAC_MIN_OS[c.arch]

    for name, path in sorted(files.items()):
        output = c.run("{{ otool }} -l {{ path }}", path=path, capture=True)

        try:
            prebuilt_python.check_min_os(output, limit, name)
        except prebuilt_python.PrebuiltError as e:
            raise SystemExit(f"{c.task_name}: {e}")


@task(kind="platform", platforms="ios", always=True)
def prebuilt_ios(c: Context):
    """
    Unpacks python.org's iOS XCframework, and installs the part of it an app build needs (see
    prebuilt.ios_framework_files) as renios's prototype/Frameworks/Python.xcframework. The Xcode project links
    and embeds it, and its build script installs the extension modules from it.
    """

    wanted = prebuilt_python.IOS_EXTENSIONS
    unpacked = c.path("{{ tmp }}/prebuilt/ios")

    def invalidate():
        for arch in prebuilt_python.IOS_SLICES:
            invalidate_python_dependents(c, "ios-" + arch)

    c.unpack_prebuilt("ios", unpacked, wanted, on_change=invalidate)

    source = unpacked / "Python.xcframework"
    files = [str(i.relative_to(source)) for i in source.rglob("*") if i.is_file() and not i.is_symlink()]

    try:
        kept = prebuilt_python.ios_framework_files(files, wanted)
    except prebuilt_python.PrebuiltError as e:
        raise SystemExit(f"{c.task_name}: {e}")

    # Build the new copy beside the installed one, then replace the whole directory.
    final = c.path("{{ renios }}/prototype/Frameworks/Python.xcframework")
    new = final.with_name(final.name + ".new")

    for leftover in (new, final.with_name(final.name + ".old")):
        if leftover.exists():
            shutil.rmtree(leftover)

    for relative in kept:
        destination = new / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, destination)

    prebuilt_python.swap_directory(new, final)


@task(kind="arch", platforms="ios", always=True)
def ios_headers(c: Context):
    """
    Puts the headers of this architecture's slice of the iOS XCframework in {{ install }}/include/{{ pythonver }}.
    The record that this architecture's libraries match the current Python is removed first; link_ios writes it
    again once they have been compiled against these headers.
    """

    (c.path("{{ install }}") / prebuilt_python.IOS_SLICE_STAMP).unlink(missing_ok=True)

    location = prebuilt_python.IOS_SLICES[c.arch]
    headers = c.path("{{ tmp }}/prebuilt/ios/Python.xcframework") / location.slice / "Python.framework" / "Headers"

    c.copytree(str(headers), "{{ install }}/include/{{ pythonver }}")


@task(kind="arch", platforms="web", always=True)
def build_web(c: Context):
    """
    Compiles Python for the web from python.org's source, as Platforms/emscripten in that source does but without
    dynamic linking: the extension modules are linked into libpython, and Ren'Py's web runtime links that.

    How the interpreter is built depends on --web-async (see prebuilt.web_configure_args). This only runs when
    {{ install }} doesn't hold the Python that would be built now, or when this task's completion marker has
    been removed to ask for a new build. The stamp, which records the source, the mode
    and the revision of these steps, is removed first and written last, so an interrupted build or a change of
    mode starts again from an empty build directory.
    """

    try:
        mode = prebuilt_python.check_web_async(c.args.web_async)
        prebuilt_python.check_versions(prebuilt_python.ARCHIVES.values())
    except prebuilt_python.PrebuiltError as e:
        raise SystemExit(f"{c.task_name}: {e}")

    record = prebuilt_python.ARCHIVES["source"]
    stamp = c.path("{{ install }}") / prebuilt_python.WEB_STAMP
    # The patches are part of what is built, so a changed patch also builds Python again.
    patches = c.path("{{ patches }}") / ("Python-" + prebuilt_python.PYTHON_VERSION)
    # The same files Context.patchdir applies.
    applied = sorted([*patches.glob("*.diff"), *patches.glob("*.patch")])
    inputs = {i.name: prebuilt_python.hash_file(i) for i in applied}

    wanted = prebuilt_python.web_python_inputs(mode, prebuilt_python.WEB_DISABLED_MODULES)
    expected = prebuilt_python.source_build_stamp(record, wanted, prebuilt_python.WEB_SOURCE_RECIPE, inputs)

    # The marker is missing after `rebuild`, `clean --platform web` and a change of mode, which all ask for a
    # new build even when the stamp matches.
    completed = (c.path("{{ tmp }}/complete") / c.task_name).exists()

    if not prebuilt_python.needs_source_build(prebuilt_python.read_stamp(stamp), expected, completed):
        return

    c.download(record.url, record.filename, record.sha256)

    stamp.unlink(missing_ok=True)

    # What the previous Python installed, which may be another version or mode.
    c.rmtree("{{ install }}/include/{{ pythonver }}")
    c.rmtree("{{ install }}/lib/{{ pythonver }}")
    c.rmtree("{{ install }}/lib/{{ pythonver }}-static")
    c.unlink("{{ install }}/lib/lib{{ pythonver }}.a")

    c.clean()
    c.run("tar xaf {{ tmp }}/tars/{{ filename }}", filename=record.filename)
    c.chdir("Python-" + prebuilt_python.PYTHON_VERSION)
    c.patchdir("Python-" + prebuilt_python.PYTHON_VERSION)

    c.env("CONFIG_SITE", "Platforms/emscripten/config.site-wasm32-emscripten")

    # xz's pkg-config file asks for threads, which would make the link require shared memory.
    c.env("LIBLZMA_CFLAGS", "-I{{ install }}/include")
    c.env("LIBLZMA_LIBS", "-L{{ install }}/lib -llzma")

    c.var("python_args", " ".join(prebuilt_python.web_python_args(mode)))
    c.env("CFLAGS", "{{ CFLAGS }} {{ python_args }}")

    c.run(
        """
        {{configure}} {{ cross_config }}
        --prefix="{{ install }}"
        --with-build-python={{host}}/bin/python3
        --without-pymalloc
        --disable-shared
        --disable-ipv6
        --enable-big-digits=30
        --disable-test-modules
        --without-ensurepip
        {{ mode_args }}
        """,
        mode_args=" ".join(prebuilt_python.web_configure_args(mode)),
    )

    with open(c.path("Modules/Setup.local"), "w") as f:
        f.write("*disabled*\n")
        f.write("".join(i + "\n" for i in sorted(prebuilt_python.WEB_DISABLED_MODULES)))

    c.run("""{{ make }}""")
    c.run("""{{ make }} install""")

    # libpython does not include the libraries Python's build makes for its hash and XML modules. link_web links
    # every library in this directory.
    static = c.path("{{ install }}/lib/{{ pythonver }}-static")
    static.mkdir(parents=True)

    libraries = sorted(c.path(".").glob("Modules/**/*.a"))

    if not libraries:
        raise SystemExit(f"{c.task_name}: the Python build made none of the libraries its modules need.")

    for library in libraries:
        shutil.copy2(library, static / library.name)

    stamp.write_text(expected)


def get_uv_lock_requirements(lock_path: str | Path) -> list[str]:
    """
    Parses a uv.lock file and returns pinned requirements ("name==version") for the main (non-dev)
    dependencies of the project at the lock file's root, including transitive dependencies.
    """
    with open(lock_path, "rb") as f:
        lock_data = tomllib.load(f)

    # uv.lock stores package information in a list of tables named [[package]]
    packages: dict[str, list[dict]] = {}

    for pkg in lock_data.get("package", []):
        packages.setdefault(pkg["name"], []).append(pkg)

    roots = [
        pkg
        for pkgs in packages.values()
        for pkg in pkgs
        if pkg.get("source", {}).get("virtual") == "." or pkg.get("source", {}).get("editable") == "."
    ]

    if len(roots) != 1:
        raise RuntimeError(f"Expected exactly one root project in {lock_path}, found {len(roots)}.")

    def find(dep: dict) -> dict:
        candidates = packages.get(dep["name"], [])

        # When a package is locked at multiple versions, the dependency names the version it uses.
        if "version" in dep:
            candidates = [pkg for pkg in candidates if pkg["version"] == dep["version"]]

        if len(candidates) != 1:
            raise RuntimeError(f"Could not find a unique locked version of {dep['name']!r} in {lock_path}.")

        return candidates[0]

    # Only "dependencies" is followed; dev dependencies live in "dev-dependencies" and are skipped.
    found: dict[tuple[str, str], dict] = {}
    pending = list(roots[0].get("dependencies", []))

    while pending:
        pkg = find(pending.pop())
        key = (pkg["name"], pkg["version"])

        if key in found:
            continue

        found[key] = pkg
        pending.extend(pkg.get("dependencies", []))

    return [f"{name}=={version}" for name, version in sorted(found)]


@task(kind="host", platforms="all", always=True)
def pip(c: Context):
    """
    Installs the pure-Python packages Ren'Py ships, as pinned by the engine's uv.lock, into {{ host }}/renpy-site.
    That directory is separate from the host Python, which is replaced when its version changes.
    """

    lock_path = c.path("{{renpy}}/uv.lock")

    with open(lock_path, "rb") as f:
        lock_hash = hashlib.sha256(f.read()).hexdigest()

    hash_path = c.path("{{ host }}/renpy-site/uv.lock.hash")

    if hash_path.exists():
        with open(hash_path) as f:
            if f.read().strip() == lock_hash:
                return

    # pip does not remove what an earlier install into a --target directory left behind, so a package or module
    # that uv.lock no longer calls for would stay, and ship. The tasks that add Ren'Py's own modules to this
    # directory run after this one on every build.
    # The hash goes first, so that an interrupted removal can't leave it beside a partial install.
    hash_path.unlink(missing_ok=True)
    c.rmtree("{{ host }}/renpy-site")

    c.var("requirements", " ".join(get_uv_lock_requirements(lock_path)))

    c.run(
        "{{ hostpython }} -s -m pip install --no-compile --upgrade --target {{ host }}/renpy-site {{ requirements }}"
    )

    with open(hash_path, "w") as f:
        f.write(lock_hash)
