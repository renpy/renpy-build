from renpybuild.context import Context
from renpybuild.task import task
from renpybuild import prebuilt

import os
import shlex

mingw_version_tag = "20241217"
mingw_version = f"llvm-mingw-{mingw_version_tag}-ucrt-ubuntu-20.04-x86_64"

@task(kind="cross", platforms="windows")
def download(c: Context):

    c.var("mingw_version_tag", mingw_version_tag)
    c.var("mingw_version", mingw_version)

    url = "https://github.com/mstorsjo/llvm-mingw/releases/download/{{ mingw_version_tag }}/{{ mingw_version }}.tar.xz"
    dest = f"{mingw_version}.tar.xz"

    c.download(url, dest)


@task(kind="cross", platforms="windows")
def unpack(c: Context):
    c.var("mingw_version", mingw_version)

    c.clean("{{cross}}")
    c.chdir("{{cross}}")

    c.run("tar xaf {{ tmp }}/tars/{{mingw_version}}.tar.xz")
    c.run("ln -s {{mingw_version}} llvm-mingw")


@task(kind="cross", platforms="android", always=True)
def build_android(c: Context):

    if c.path("{{cross}}/{{ndk_version}}").exists():
        return

    c.clean("{{cross}}")
    c.chdir("{{cross}}")

    c.run("""unzip -q {{ tars }}/{{ndk_version}}-linux.zip""")


@task(kind="cross", platforms="mac")
def build_mac(c: Context):
    c.clean("{{ cross }}")
    c.chdir("{{ cross }}")

    c.run("tar xaf {{ tars }}/MacOSX12.3.sdk.tar.bz2")
    c.run("ln -s MacOSX.sdk sdk")


@task(kind="cross", platforms="ios", archs="armv7s,arm64")
def build_ios(c: Context):

    c.clean("{{ cross }}")
    c.chdir("{{ cross }}")

    tarball = c.path("{{ tars }}/iPhoneOS.sdk.tar.gz")

    if not tarball.exists():
        raise RuntimeError("Missing required iOS SDK tarball: {{ tars }}/iPhoneOS.sdk.tar.gz")

    c.run("tar xaf " + shlex.quote(str(tarball)))

    sdk_dir = c.path("iPhoneOS.sdk")

    if not sdk_dir.exists():
        raise RuntimeError("Expected unpacked SDK directory missing: {{ cross }}/iPhoneOS.sdk")

    for tbd in sdk_dir.rglob("*.tbd"):
        if tbd.is_symlink():
            continue

        text = tbd.read_text(encoding="utf-8")
        new_text = text.replace("[ arm64-ios, arm64e-ios, arm64e.x1-ios ]", "[ arm64-ios, arm64e-ios ]")
        new_text = new_text.replace("[ arm64e-ios, arm64e.x1-ios ]", "[ arm64-ios, arm64e-ios ]")

        if new_text != text:
            tbd.write_text(new_text, encoding="utf-8")

    os.symlink("iPhoneOS.sdk", c.path("sdk"))


@task(kind="cross", platforms="ios", archs="sim-arm64,sim-x86_64")
def build_ios_sim(c: Context):

    c.clean("{{ cross }}")
    c.chdir("{{ cross }}")

    tarball = c.path("{{ tars }}/iPhoneSimulator.sdk.tar.gz")

    if not tarball.exists():
        raise RuntimeError("Missing required iOS simulator SDK tarball: {{ tars }}/iPhoneSimulator.sdk.tar.gz")

    c.run("tar xaf " + shlex.quote(str(tarball)))

    sdk_dir = c.path("iPhoneSimulator.sdk")

    if not sdk_dir.exists():
        raise RuntimeError("Expected unpacked SDK directory missing: {{ cross }}/iPhoneSimulator.sdk")

    os.symlink("iPhoneSimulator.sdk", c.path("sdk"))


@task(platforms="ios")
def mockrt(c: Context):
    c.clean()
    c.run("{{ CC }} {{ CFLAGS }} -c {{ source }}/mockrt.c")
    c.run("mkdir -p {{ install }}/lib")
    c.run("{{ AR }} --format=darwin rc {{ install }}/lib/libmockrt.a mockrt.o")
    c.run("{{ RANLIB }} {{ install }}/lib/libmockrt.a")


@task(platforms="web")
def emsdk(c: Context):
    c.var("emsdk_version", "7.0.5")

    c.clean("{{ cross }}")
    c.clone("https://github.com/emscripten-core/emsdk/", directory="{{ cross }}")

    c.chdir("{{ cross }}")
    c.run("./emsdk install {{ emsdk_version }}")
    c.run("./emsdk activate {{ emsdk_version }}")

    # Run fpcast-emu after post-emscripten. In emscripten's own order, a link that combines
    # -sEMULATE_FUNCTION_POINTER_CASTS with setjmp or C++ exceptions fails in wasm-opt.
    c.chdir("{{ cross }}/upstream/emscripten")
    c.patch("emscripten-fpcast-emu-order.diff")


@task(platforms="web")
def embuilder(c: Context):
    c.run("embuilder build bzip2")
    c.run("embuilder build zlib")
    c.run("embuilder build libjpeg")
    c.run("embuilder build libpng")


@task(platforms="web", always=True)
def check_web_async(c: Context):
    """
    Makes every web library build again when --web-async differs from the mode the libraries in the install
    directory were compiled for, or when that mode is unknown.
    """

    stamp = c.path("{{ install }}") / prebuilt.WEB_MODE_STAMP

    if prebuilt.reset_web_mode(stamp, c.path("{{ tmp }}/complete"), c.args.web_async):
        print(f"Building every web library for --web-async {c.args.web_async}.")
