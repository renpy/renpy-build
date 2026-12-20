import hashlib
import tomllib
from pathlib import Path

from renpybuild.context import Context
from renpybuild.task import annotator, task

version = "3.14.3"
win_version = "3.14.3"
web_version = "3.14.3"


@annotator
def annotate(c: Context):
    c.var("pythonver", "python3.14")
    c.var("pycver", "314")

    c.include("{{ install }}/include/{{ pythonver }}")


@task(kind="arch", platforms="linux,mac,android,ios")
def unpack(c: Context):
    c.clean()

    c.var("version", version)
    c.run("tar xaf {{source}}/Python-{{version}}.tar.xz")


@task(kind="arch", platforms="windows")
def unpack_windows(c: Context):
    c.clean()
    c.var("version", win_version)

    download_dir = c.expand("{{ tmp }}/downloads/cpython-mingw-{{ version }}")
    if not c.path(download_dir).exists():
        c.var("repo", "https://github.com/msys2-contrib/cpython-mingw")
        c.clone("{{ repo }}", "--branch mingw-v{{ version }}", directory=download_dir)

    c.copytree(download_dir, "cpython-mingw")


def patch_common(c: Context):
    c.copy(
        "{{ source }}/Python-{{ version }}-Setup.local",
        "Modules/Setup.local",
    )

    c.patch("Python-{{ version }}/static-hacl.diff")


@task(kind="arch", platforms="linux,mac")
def patch_posix(c: Context):
    c.var("version", version)

    c.chdir("Python-{{ version }}")

    patch_common(c)

    c.patch("Python-{{ version }}/cross-darwin.diff")

    c.run(""" autoreconf -vfi """)


@task(kind="arch", platforms="ios")
def patch_ios(c: Context):
    c.var("version", version)

    c.chdir("Python-{{ version }}")
    c.patch("Python-{{ version }}/ios-posixmodule.diff")

    c.run("cp {{patches}}/_scproxy.pyx Modules")
    c.chdir("Modules")
    c.run("rm -f _scproxy.c")
    c.run("cython _scproxy.pyx")


@task(kind="arch", platforms="android")
def patch_android(c: Context):
    c.var("version", version)

    c.chdir("Python-{{ version }}")

    patch_common(c)

    c.patch("Python-{{ version }}/3.14_armv7l_fix.patch")
    c.patch("Python-{{ version }}/3.14_fix_remote_debug.patch")

    c.run(""" autoreconf -vfi """)


@task(kind="arch", platforms="windows")
def patch_windows(c: Context):
    c.var("version", win_version)

    c.chdir("cpython-mingw")

    patch_common(c)

    c.patch("Python-{{ version }}/single-dllmain.diff")

    c.run(""" autoreconf -vfi """)


def common(c: Context):
    c.var("version", version)
    c.env("CONFIG_SITE", "config.site")
    c.env("PYTHON_FOR_BUILD", "{{ host }}/bin/python3")
    c.env("MODULE_BUILDTYPE", "static")
    c.env("LIBHACL_LDEPS_LIBTYPE", "STATIC")

    if c.platform == "windows":
        c.chdir("cpython-mingw")
    else:
        c.chdir("Python-{{ version }}")

    with open(c.path("config.site"), "w") as f:
        f.write("ac_cv_file__dev_ptmx=no\n")
        f.write("ac_cv_file__dev_ptc=no\n")


def common_post(c: Context):
    c.run("""{{ make }}""")
    c.run("""{{ make }} install""")

    # Add things that Python does not archive into libpython.
    files: list[str] = []

    # HACL files.
    hacl_dir = c.path("{{ build }}/Python-{{ version }}/Modules/_hacl")
    files += [str(f) for f in hacl_dir.glob("*.o")]

    # Expat files.
    expat_dir = c.path("{{ build }}/Python-{{ version }}/Modules/expat")
    files += [str(f) for f in expat_dir.glob("*.o")]

    c.run("{{ AR }} rcs {{ install }}/lib/lib{{ pythonver }}.a " + " ".join(files))

    c.copy("{{ host }}/bin/python3", "{{ install }}/bin/hostpython3")

    for i in ["_sysconfigdata__linux_x86_64-linux-gnu.py"]:
        c.var("i", i)

        c.copy("{{ host }}/lib/{{pythonver}}/{{ i }}", "{{ install }}/lib/{{pythonver}}/{{ i }}")


@task(kind="arch", platforms="linux,mac")
def build_posix(c: Context):
    common(c)

    c.run("""
        {{configure}} {{ cross_config }}
        --prefix="{{ install }}"
        --with-build-python={{host}}/bin/python3
        --with-ensurepip=no
        --enable-ipv6
        --without-mimalloc
        --disable-test-modules
        """)

    common_post(c)


@task(kind="arch", platforms="ios")
def build_ios(c: Context):
    common(c)

    with open(c.path("config.site"), "a") as f:
        f.write("ac_cv_little_endian_double=yes\n")
        # f.write("ac_cv_header_langinfo_h=no\n")
        f.write("ac_cv_func_getentropy=no\n")
        f.write("ac_cv_have_long_long_format=yes\n")
        f.write("ac_cv_func_clock_settime=no\n")
        f.write("ac_cv_func_dup3=no\n")
        f.write("ac_cv_func_pipe2=no\n")

    c.run("""
        {{configure}} {{ cross_config }}
        --prefix="{{ install }}"
        --disable-toolbox-glue
        --enable-ipv6
        --with-build-python={{host}}/bin/python3
        --with-ensurepip=no
    """)

    common_post(c)


@task(kind="arch", platforms="android")
def build_android(c: Context):
    common(c)

    with open(c.path("config.site"), "a") as f:
        f.write("ac_cv_little_endian_double=yes\n")
        f.write("ac_cv_header_langinfo_h=no\n")

    c.run("""
        {{configure}} {{ cross_config }}
        --prefix="{{ install }}"
        --with-build-python={{host}}/bin/python3
        --with-ensurepip=no
        --enable-ipv6
        --without-mimalloc
        --disable-test-modules
        """)

    common_post(c)


@task(kind="arch", platforms="windows")
def build_windows(c: Context):
    common(c)

    c.env("MSYSTEM", "MINGW")
    c.env("CFLAGS", "{{ CFLAGS }} ")
    c.env("LIBS", "-lws2_32 -lcrypt32")

    c.run("""
        {{configure}} {{ cross_config }}
        --prefix="{{ install }}"
        --with-build-python={{host}}/bin/python3
        --enable-shared
        --without-static-libpython
        --with-openssl={{ install }}
        --with-openssl-rpath=no
        --with-ensurepip=no
        --disable-ipv6
        --without-mimalloc
        --disable-test-modules
    """)

    common_post(c)


@task(kind="arch", platforms="web")
def build_web(c: Context):
    c.var("version", web_version)

    c.clean()
    c.run("tar xaf {{source}}/Python-{{version}}.tar.xz")

    c.chdir("Python-{{ version }}")

    c.copy(
        "{{ source }}/Python-{{ version }}-Setup.local",
        "Modules/Setup.local",
    )

    c.env("PYTHON_FOR_BUILD", "{{ host }}/web/bin/python3")
    c.env("CONFIG_SITE", "Tools/wasm/emscripten/config.site-wasm32-emscripten")
    c.env("CFLAGS", "{{ CFLAGS }} -DPY_CALL_TRAMPOLINE")
    c.env("CXXFLAGS", " {{ CXXFLAGS }} -DPY_CALL_TRAMPOLINE")
    c.env("PKG_CONFIG", "pkg-config")

    c.run("""
        {{configure}} {{ cross_config }}
        --prefix="{{ install }}"
        --with-build-python={{host}}/bin/python3
        --enable-wasm-pthreads
        --disable-shared
        --disable-ipv6
        --without-pymalloc
        --disable-test-modules
        """)

    c.run("""{{ make }}""")

    # c.run("""python3 {{ root }}/tools/opfunc/opfunc_transform.py Python/ceval.c""")

    # c.run("""{{ make }}""")

    c.run("""{{ make }} install""")
    c.copy("{{ host }}/bin/python3", "{{ install }}/bin/hostpython3")

    for i in ["_sysconfigdata__linux_x86_64-linux-gnu.py"]:
        c.var("i", i)

        c.copy("{{ host }}/lib/{{pythonver}}/{{ i }}", "{{ install }}/lib/{{pythonver}}/{{ i }}")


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


@task(kind="arch", platforms="all", always=True)
def pip(c: Context):
    lock_path = c.path("{{renpy}}/uv.lock")

    with open(lock_path, "rb") as f:
        lock_hash = hashlib.sha256(f.read()).hexdigest()

    hash_path = c.path("{{ build }}/uv.lock.hash")

    if hash_path.exists():
        with open(hash_path) as f:
            if f.read().strip() == lock_hash:
                return

    c.var("requirements", " ".join(get_uv_lock_requirements(lock_path)))

    c.run("{{ install }}/bin/hostpython3 -s -m ensurepip")
    c.run("{{ install }}/bin/hostpython3 -s -m pip install --no-compile --upgrade {{ requirements }}")

    with open(hash_path, "w") as f:
        f.write(lock_hash)
