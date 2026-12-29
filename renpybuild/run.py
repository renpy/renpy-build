import os
import re
import sys
import shlex
import subprocess
import sysconfig

from concurrent.futures import Future, ThreadPoolExecutor, as_completed

from . import prebuilt
from .context import Context

# This caches the results of emsdk_environment.
emsdk_cache: dict[str, str] = {}


def emsdk_environment(c):
    """
    Loads the emsdk environment into `c`.
    """

    emsdk = c.path("{{ cross }}/emsdk")

    if not emsdk.exists():
        return

    if not emsdk_cache:
        env = dict(os.environ)
        env["EMSDK_BASH"] = "1"
        env["EMSDK_QUIET"] = "1"

        bash = subprocess.check_output([str(emsdk), "construct_env"], env=env, text=True)

        for l in bash.split("\n"):
            m = re.match(r"export (\w+)=\"(.*?)\";?$", l)
            if m:
                emsdk_cache[m.group(1)] = m.group(2)

    for k, v in emsdk_cache.items():
        c.env(k, v)


def llvm(c, bin="", prefix="", suffix="-22", clang_args="", use_ld=True):

    if bin:
        c.env("PATH", bin + ":{{ PATH }}")
        if not bin.endswith("/"):
            bin += "/"

    c.var("llvm_bin", bin)
    c.var("llvm_prefix", prefix)
    c.var("llvm_suffix", suffix)

    c.expand("{{llvm_bin}}lld{{llvm_suffix}}")

    if use_ld:
        clang_args = "-fuse-ld=lld -Wno-unused-command-line-argument " + clang_args

    if c.platform == "ios":
        c.var("cxx_clang_args", "-stdlib=libc++ -I{{cross}}/sdk/usr/include/c++")
    elif c.platform == "mac" or c.platform == "ios":
        c.var("cxx_clang_args", "-stdlib=libc++")
    else:
        c.var("cxx_clang_args", "")

    c.var("clang_args", clang_args)

    c.env("CC", "ccache {{llvm_bin}}{{llvm_prefix}}clang{{llvm_suffix}} {{ clang_args }} -std=gnu17")
    c.env(
        "CXX",
        "ccache {{llvm_bin}}{{llvm_prefix}}clang++{{llvm_suffix}} {{ clang_args }} -std=gnu++17 {{ cxx_clang_args }}",
    )
    c.env("CPP", "ccache {{llvm_bin}}{{llvm_prefix}}clang{{llvm_suffix}} {{ clang_args }} -E")
    c.env("OBJC", "ccache {{llvm_bin}}{{llvm_prefix}}clang{{llvm_suffix}} {{ clang_args }} ")

    c.env("AR", "{{llvm_bin}}llvm-ar{{llvm_suffix}}")
    c.env("RANLIB", "{{llvm_bin}}llvm-ranlib{{llvm_suffix}}")
    c.env("STRIP", "{{llvm_bin}}llvm-strip{{llvm_suffix}}")
    c.env("NM", "{{llvm_bin}}llvm-nm{{llvm_suffix}}")
    c.env("READELF", "{{llvm_bin}}llvm-readelf{{llvm_suffix}}")

    c.env("WINDRES", "{{llvm_bin}}{{llvm_prefix}}windres{{llvm_suffix}}")
    c.env("INSTALL_NAME_TOOL", "{{llvm_bin}}{{llvm_prefix}}llvm-install-name-tool{{llvm_suffix}}")

    if c.platform == "windows":
        c.env("RC", "{{WINDRES}}")

    c.var("lipo", "{{llvm_bin}}llvm-lipo{{llvm_suffix}}")
    c.var("otool", "{{llvm_bin}}llvm-otool{{llvm_suffix}}")


def android_llvm(c, arch):
    # The API level is also in the three ANDROID_PLATFORM settings below and rapt's minSdkVersion.

    if arch == "armv7a":
        eabi = "eabi"
    else:
        eabi = ""

    llvm(
        c,
        bin="{{cross}}/{{ndk_version}}/toolchains/llvm/prebuilt/linux-x86_64/bin",
        prefix=f"{arch}-linux-android{eabi}{prebuilt.ANDROID_API_LEVEL}-",
        suffix="",
        clang_args="",
        use_ld=False,
    )


def build_environment(c):
    """
    Sets up the build environment inside the context.
    """

    if c.platform == "web" and c.kind not in ("host", "cross"):
        emsdk_environment(c)

    if c.platform == "android":
        c.var("ndk_version", "android-ndk-r29")

    cpuccount = os.cpu_count()

    if cpuccount is None:
        cpuccount = 4

    if cpuccount > 12:
        cpuccount -= 4

    c.var("make", "nice make -j " + str(cpuccount))
    c.var("configure", "./configure")
    c.var("cmake_configure", "cmake")

    c.var("sysroot", c.tmp / f"sysroot.{c.platform}-{c.arch}")
    c.var("build_platform", sysconfig.get_config_var("HOST_GNU_TYPE"))

    c.env("CPPFLAGS", "-I{{ install }}/include  -DSDL_MAIN_HANDLED")
    c.env("CFLAGS", "-O3 -I{{ install }}/include -DSDL_MAIN_HANDLED")
    c.env("LDFLAGS", "-O3 -L{{install}}/lib")

    c.env("PATH", "{{ host }}/bin:{{ PATH }}")

    if (c.platform == "linux") and (c.arch == "x86_64"):
        c.var("host_platform", "x86_64-linux-gnu")
    elif (c.platform == "linux") and (c.arch == "aarch64"):
        c.var("host_platform", "aarch64-linux-gnu")
    elif (c.platform == "linux") and (c.arch == "armv7l"):
        c.var("host_platform", "arm-linux-gnueabihf")
    elif (c.platform == "windows") and (c.arch == "x86_64"):
        c.var("host_platform", "x86_64-w64-mingw32")
    elif (c.platform == "mac") and (c.arch == "x86_64"):
        c.var("host_platform", "x86_64-apple-darwin14")
    elif (c.platform == "mac") and (c.arch == "arm64"):
        c.var("host_platform", "arm-apple-darwin21.6.0")
    elif (c.platform == "android") and (c.arch == "x86_64"):
        c.var("host_platform", "x86_64-linux-android")
    elif (c.platform == "android") and (c.arch == "arm64_v8a"):
        c.var("host_platform", "aarch64-linux-android")
    elif (c.platform == "android") and (c.arch == "armeabi_v7a"):
        c.var("host_platform", "armv7a-linux-androideabi")
    elif (c.platform == "ios") and (c.arch == "arm64"):
        c.var("host_platform", "arm-apple-darwin")
    elif (c.platform == "ios") and (c.arch == "armv7s"):
        c.var("host_platform", "arm-apple-darwin")
    elif (c.platform == "ios") and (c.arch == "sim-arm64"):
        c.var("host_platform", "arm-apple-darwin")
    elif (c.platform == "ios") and (c.arch == "sim-x86_64"):
        c.var("host_platform", "x86_64-apple-darwin")
    elif (c.platform == "web") and (c.arch == "wasm"):
        c.var("host_platform", "wasm32-unknown-emscripten")

    if (c.platform == "linux") and (c.arch == "x86_64"):
        c.var("architecture_name", "x86_64-linux-gnu")
    elif (c.platform == "linux") and (c.arch == "aarch64"):
        c.var("architecture_name", "aarch64-linux-gnu")
    elif (c.platform == "linux") and (c.arch == "armv7l"):
        c.var("architecture_name", "arm-linux-gnueabihf")

    if (c.platform == "ios") and (c.arch == "arm64"):
        c.var("sdl_host_platform", "arm-ios-darwin21")
    elif (c.platform == "ios") and (c.arch == "armv7s"):
        c.var("sdl_host_platform", "arm-ios-darwin21")
    elif (c.platform == "ios") and (c.arch == "sim-arm64"):
        c.var("sdl_host_platform", "arm-ios-darwin21")
    elif (c.platform == "ios") and (c.arch == "sim-x86_64"):
        c.var("sdl_host_platform", "x86_64-ios-darwin21")
    else:
        c.var("sdl_host_platform", "{{ host_platform }}")

    if (c.platform == "ios") and (c.arch == "arm64"):
        c.var("ffi_host_platform", "aarch64-ios-darwin21")
    elif (c.platform == "ios") and (c.arch == "sim-arm64"):
        c.var("ffi_host_platform", "aarch64-ios-darwin21")
    elif (c.platform == "mac") and (c.arch == "arm64"):
        c.var("ffi_host_platform", "aarch64-apple-darwin21.6.0")
    else:
        c.var("ffi_host_platform", "{{ host_platform }}")

    if (c.platform == "ios") and (c.arch == "arm64"):
        c.env("IPHONEOS_DEPLOYMENT_TARGET", "15.0")
    elif (c.platform == "ios") and (c.arch == "armv7s"):
        c.env("IPHONEOS_DEPLOYMENT_TARGET", "15.0")
    elif (c.platform == "ios") and (c.arch == "sim-arm64"):
        c.env("IPHONEOS_DEPLOYMENT_TARGET", "15.0")
    elif (c.platform == "ios") and (c.arch == "sim-x86_64"):
        c.env("IPHONEOS_DEPLOYMENT_TARGET", "15.0")

    c.env("PKG_CONFIG_PATH", "{{ install }}/lib/pkgconfig")

    if c.kind in ("host", "cross"):
        llvm(c)
        c.env("LDFLAGS", "{{ LDFLAGS }} -L{{install}}/lib64")

        # c.var("cmake_system_name", "Linux")
        # c.var("cmake_system_processor", "x86_64")
        c.var("cmake_args", "-DCMAKE_FIND_ROOT_PATH={{ install }}")

    elif (c.platform == "linux") and (c.arch == "x86_64"):
        llvm(c, clang_args="-target {{ host_platform }} --sysroot {{ sysroot }} -fPIC -pthread")
        c.env("LDFLAGS", "{{ LDFLAGS }} -L{{install}}/lib64")
        c.env(
            "PKG_CONFIG_LIBDIR",
            "{{ sysroot }}/usr/lib/{{ architecture_name }}/pkgconfig:{{ sysroot }}/usr/share/pkgconfig",
        )
        # c.env("PKG_CONFIG_SYSROOT_DIR", "{{ sysroot }}")

        c.var("cmake_system_name", "Linux")
        c.var("cmake_system_processor", "x86_64")
        c.var("cmake_args", "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ sysroot }}' -DCMAKE_SYSROOT={{ sysroot }}")

    elif (c.platform == "linux") and (c.arch == "aarch64"):
        llvm(c, clang_args="-target {{ host_platform }} --sysroot {{ sysroot }} -fPIC -pthread")
        c.env("LDFLAGS", "{{ LDFLAGS }} -L{{install}}/lib64")
        c.env(
            "PKG_CONFIG_LIBDIR",
            "{{ sysroot }}/usr/lib/{{ architecture_name }}/pkgconfig:{{ sysroot }}/usr/share/pkgconfig",
        )
        # c.env("PKG_CONFIG_SYSROOT_DIR", "{{ sysroot }}")

        c.var("cmake_system_name", "Linux")
        c.var("cmake_system_processor", "aarch64")
        c.var("cmake_args", "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ sysroot }}' -DCMAKE_SYSROOT={{ sysroot }}")

    elif (c.platform == "linux") and (c.arch == "armv7l"):
        llvm(
            c,
            clang_args="-target {{ host_platform }} --sysroot {{ sysroot }} -fPIC -pthread -mfpu=neon -mfloat-abi=hard",
        )
        c.env("LDFLAGS", "{{ LDFLAGS }} -L{{install}}/lib32")
        c.env(
            "PKG_CONFIG_LIBDIR",
            "{{ sysroot }}/usr/lib/{{ architecture_name }}/pkgconfig:{{ sysroot }}/usr/share/pkgconfig",
        )
        # c.env("PKG_CONFIG_SYSROOT_DIR", "{{ sysroot }}")

        c.var("cmake_system_name", "Linux")
        c.var("cmake_system_processor", "armv7")
        c.var("cmake_args", "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ sysroot }}' -DCMAKE_SYSROOT={{ sysroot }}")

    elif (c.platform == "windows") and (c.arch == "x86_64"):
        c.env("CFLAGS", "{{ CFLAGS }}")
        c.env("LDFLAGS", "{{ LDFLAGS }} -L{{install}}/lib64")

        llvm(
            c,
            bin="{{ cross }}/llvm-mingw/bin",
            prefix="x86_64-w64-mingw32-",
            suffix="",
            clang_args="-target {{ host_platform }} --sysroot {{ cross }}/llvm-mingw/x86_64-w64-mingw32 -fPIC -pthread",
            use_ld=False,
        )

        c.var("cmake_system_name", "Windows")
        c.var("cmake_system_processor", "x86_64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ cross }}/llvm-mingw/x86_64-w64-mingw32' -DCMAKE_SYSROOT={{ cross }}/llvm-mingw/x86_64-w64-mingw32",
        )

    elif (c.platform == "android") and (c.arch == "x86_64"):
        android_llvm(c, "x86_64")

        c.env("CFLAGS", "{{ CFLAGS }}")
        c.env("LDFLAGS", "{{ LDFLAGS }} -Wl,-z,max-page-size=16384")

        c.var("cmake_system_name", "Android")
        c.var("cmake_system_processor", "x86_64")
        c.var("android_abi", "x86_64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH={{ install }} -DCMAKE_TOOLCHAIN_FILE={{cross}}/{{ndk_version}}/build/cmake/android.toolchain.cmake -DANDROID_ABI={{ android_abi }} -DANDROID_PLATFORM=android-24 -DANDROID_USE_LEGACY_TOOLCHAIN_FILE=OFF",
        )

    elif (c.platform == "android") and (c.arch == "arm64_v8a"):
        android_llvm(c, "aarch64")

        c.env("CFLAGS", "{{ CFLAGS }}")
        c.env("LDFLAGS", "{{ LDFLAGS }} -Wl,-z,max-page-size=16384")

        c.var("cmake_system_name", "Android")
        c.var("cmake_system_processor", "aarch64")
        c.var("android_abi", "arm64-v8a")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH={{ install }} -DCMAKE_TOOLCHAIN_FILE={{cross}}/{{ndk_version}}/build/cmake/android.toolchain.cmake -DANDROID_ABI={{ android_abi }} -DANDROID_PLATFORM=android-24 -DANDROID_USE_LEGACY_TOOLCHAIN_FILE=OFF",
        )

    elif (c.platform == "android") and (c.arch == "armeabi_v7a"):
        android_llvm(c, "armv7a")

        c.env("CFLAGS", "{{ CFLAGS }}")
        c.env("LDFLAGS", "{{ LDFLAGS }} -Wl,-z,max-page-size=16384")

        c.var("cmake_system_name", "Android")
        c.var("cmake_system_processor", "armv7-a")
        c.var("android_abi", "armeabi-v7a")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH={{ install }} -DCMAKE_TOOLCHAIN_FILE={{cross}}/{{ndk_version}}/build/cmake/android.toolchain.cmake -DANDROID_ABI={{ android_abi }} -DANDROID_PLATFORM=android-24 -DANDROID_USE_LEGACY_TOOLCHAIN_FILE=OFF",
        )

    elif (c.platform == "mac") and (c.arch == "x86_64"):
        llvm(
            c,
            clang_args="-target x86_64-apple-darwin19 --sysroot {{cross}}/sdk",
        )

        # The oldest macOS the prebuilt Python runs on. See MAC_MIN_OS in prebuilt.py.
        c.env("MACOSX_DEPLOYMENT_TARGET", "10.15")
        c.env("CFLAGS", "{{ CFLAGS }} -mmacos-version-min=10.15")
        c.env("LDFLAGS", "{{ LDFLAGS }} -mmacos-version-min=10.15")

        c.var("cmake_system_name", "Darwin")
        c.var("cmake_system_processor", "x86_64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ cross }}/sdk' -DCMAKE_SYSROOT={{ cross }}/sdk  -DCMAKE_INSTALL_NAME_TOOL={{ INSTALL_NAME_TOOL }}",
        )

    elif (c.platform == "mac") and (c.arch == "arm64"):
        llvm(
            c,
            clang_args="-target arm64-apple-macos11 --sysroot {{cross}}/sdk",
        )

        c.env("MACOSX_DEPLOYMENT_TARGET", "11.0")
        c.env("CFLAGS", "{{ CFLAGS }} -mmacos-version-min=11.0")
        c.env("LDFLAGS", "{{ LDFLAGS }} -mmacos-version-min=11.0")

        c.var("cmake_system_name", "Darwin")
        c.var("cmake_system_processor", "aarch64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ cross }}/sdk' -DCMAKE_SYSROOT={{ cross }}/sdk -DCMAKE_INSTALL_NAME_TOOL={{ INSTALL_NAME_TOOL }}",
        )

    elif (c.platform == "ios") and (c.arch == "arm64"):
        llvm(
            c,
            clang_args="-target arm64-apple-ios15.0 --sysroot {{cross}}/sdk",
        )

        c.env("CFLAGS", "{{ CFLAGS }} -miphoneos-version-min=15.0 -F{{cross}}/sdk/System/Library/SubFrameworks")
        c.env("OBJCFLAGS", "{{ OBJCFLAGS }} -miphoneos-version-min=15.0 -F{{cross}}/sdk/System/Library/SubFrameworks")
        c.env("LDFLAGS", "{{ LDFLAGS }} -miphoneos-version-min=15.0 -lmockrt")

        c.var("cmake_system_name", "iOS")
        c.var("cmake_system_processor", "aarch64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ cross }}/sdk' -DCMAKE_SYSROOT={{ cross }}/sdk -DCMAKE_OSX_SYSROOT={{ cross }}/iPhoneOS.sdk -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_INSTALL_NAME_TOOL={{ INSTALL_NAME_TOOL }}",
        )

    elif (c.platform == "ios") and (c.arch == "sim-arm64"):
        llvm(
            c,
            clang_args="-target arm64-apple-ios15.0-simulator --sysroot {{cross}}/sdk",
        )

        c.env("CFLAGS", "{{ CFLAGS }} -mios-simulator-version-min=15.0 -F{{cross}}/sdk/System/Library/SubFrameworks")
        c.env(
            "OBJCFLAGS", "{{ OBJCFLAGS }} -mios-simulator-version-min=15.0 -F{{cross}}/sdk/System/Library/SubFrameworks"
        )
        c.env("LDFLAGS", "{{ LDFLAGS }} -mios-version-min=15.0 -lmockrt")

        c.var("cmake_system_name", "iOS")
        c.var("cmake_system_processor", "aarch64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ cross }}/sdk' -DCMAKE_SYSROOT={{ cross }}/sdk -DCMAKE_OSX_SYSROOT={{ cross }}/iPhoneSimulator.sdk -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_INSTALL_NAME_TOOL={{ INSTALL_NAME_TOOL }}",
        )

    elif (c.platform == "ios") and (c.arch == "sim-x86_64"):
        llvm(
            c,
            clang_args="-target x86_64-apple-ios15.0-simulator --sysroot {{cross}}/sdk",
        )

        c.env("CFLAGS", "{{ CFLAGS }} -mios-simulator-version-min=15.0 -F{{cross}}/sdk/System/Library/SubFrameworks")
        c.env(
            "OBJCFLAGS", "{{ OBJCFLAGS }} -mios-simulator-version-min=15.0 -F{{cross}}/sdk/System/Library/SubFrameworks"
        )
        c.env("LDFLAGS", "{{ LDFLAGS }} -mios-simulator-version-min=15.0 -lmockrt")

        c.var("cmake_system_name", "iOS")
        c.var("cmake_system_processor", "x86_64")
        c.var(
            "cmake_args",
            "-DCMAKE_FIND_ROOT_PATH='{{ install }};{{ cross }}/sdk' -DCMAKE_SYSROOT={{ cross }}/sdk -DCMAKE_OSX_SYSROOT={{ cross }}/iPhoneSimulator.sdk -DCMAKE_OSX_ARCHITECTURES=x86_64 -DCMAKE_INSTALL_NAME_TOOL={{ INSTALL_NAME_TOOL }}",
        )

    elif (c.platform == "web") and (c.arch == "wasm") and (c.name != "web"):
        # Use emscripten wrapper to configure and build
        c.var("make", "emmake {{ make }}")
        c.var("configure", "emconfigure ./configure")
        c.var("cmake_configure", "emcmake cmake")

        # The exception and longjmp support depends on --web-async, and must be the same in every object linked.
        c.var("web_mode_flags", " ".join(prebuilt.web_compile_args(c.args.web_async)))
        c.var("web_exception_flags", " ".join(prebuilt.web_exception_args(c.args.web_async)))

        c.env("CFLAGS", "{{ CFLAGS }} -O3 {{ web_mode_flags }} -sUSE_LIBPNG -sUSE_LIBJPEG=1 -sUSE_BZIP2=1 -sUSE_ZLIB=1")
        c.env(
            "LDFLAGS",
            "{{ LDFLAGS }} -O3 {{ web_mode_flags }} -sUSE_LIBPNG -sUSE_LIBJPEG=1 -sUSE_BZIP2=1 -sUSE_ZLIB=1 -sEMULATE_FUNCTION_POINTER_CASTS=1",
        )

        c.var("emscriptenbin", "{{ cross }}/upstream/emscripten")
        c.var("crossbin", "{{ cross }}/upstream/bin")

        c.env("CC", "{{ emscriptenbin }}/emcc")
        c.env("CXX", "{{ emscriptenbin }}/em++")
        c.env("CPP", "{{ emscriptenbin }}/emcc -E")
        c.env("LD", "{{ emscriptenbin }}/emcc")
        c.env("LDSHARED", "{{ emscriptenbin }}/emcc")
        c.env("AR", "{{ emscriptenbin }}/emar")
        c.env("RANLIB", "{{ emscriptenbin }}/emranlib")
        c.env("STRIP", "{{ emscriptenbin }}/emstrip")
        c.env("NM", "{{ emscriptenbin }}/emnm")

        c.env("EMSCRIPTEN_TOOLS", "{{emscriptenbin}}/tools")
        c.env("EMSCRIPTEN", "{{emscriptenbin}}")

        c.env(
            "PKG_CONFIG_LIBDIR",
            "{{cross}}/upstream/emscripten/cache/sysroot/lib/pkgconfig:{{cross}}/upstream/emscripten/system/lib/pkgconfig",
        )
        # Add pkg-file search path for emscripten, since emscripten locked PKG_CONFIG_LIBDIR
        c.env("EM_PKG_CONFIG_PATH", "{{ install }}/lib/pkgconfig")

        # Tell emcc and em++ to use ccache when building
        c.env("EM_COMPILER_WRAPPER", "/usr/bin/ccache")

        # Used to find sdl2-config.
        c.env("PATH", "{{cross}}/upstream/emscripten/system/bin/:{{PATH}}")

        c.var("cmake_system_name", "Emscripten")
        c.var("cmake_system_processor", "generic")
        c.var("cmake_args", "-DCMAKE_FIND_ROOT_PATH={{ install }}")

    if c.kind not in ("host", "cross"):
        c.env("PKG_CONFIG_LIBDIR", "{{ install }}/lib/pkgconfig:{{ PKG_CONFIG_LIBDIR }}")
        c.var(
            "cmake_args",
            "{{cmake_args}} -DCMAKE_SYSTEM_NAME={{ cmake_system_name }} -DCMAKE_SYSTEM_PROCESSOR={{ cmake_system_processor }} -DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER -DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY -DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=ONLY",
        )

    c.env("PKG_CONFIG", "pkg-config --static")

    c.env("CFLAGS", "{{ CFLAGS }} -DRENPY_BUILD -DCYTHON_NO_PYINIT_EXPORT")
    c.env("CXXFLAGS", "{{ CFLAGS }}")

    if c.platform in ("mac", "ios"):
        format_args = ' -DCMAKE_C_ARCHIVE_CREATE="<CMAKE_AR> --format=darwin qc <TARGET> <LINK_FLAGS> <OBJECTS>" -DCMAKE_CXX_ARCHIVE_CREATE="<CMAKE_AR> --format=darwin qc <TARGET> <LINK_FLAGS> <OBJECTS>"'
    else:
        format_args = ""

    c.var(
        "cmake_args",
        "-G Ninja {{ cmake_args }}"
        + format_args
        + " -DCMAKE_PROJECT_INCLUDE_BEFORE={{root}}/tools/cmake_build_variables.cmake -DCMAKE_BUILD_TYPE=Release -DCMAKE_BUILD_PARALLEL_LEVEL="
        + str(cpuccount),
    )

    # Used by zlib.
    if c.kind != "host":
        c.var("cross_config", "--host={{ host_platform }} --build={{ build_platform }}")
        c.var("sdl_cross_config", "--host={{ sdl_host_platform }} --build={{ build_platform }}")
        c.var("ffi_cross_config", "--host={{ ffi_host_platform }} --build={{ build_platform }}")


def run(command, context, verbose=False, quiet=False, capture=False):
    args = shlex.split(command)

    if verbose:
        print(" ".join(shlex.quote(i) for i in args))

    if capture:
        p = subprocess.run(
            args,
            cwd=context.cwd,
            env=context.environ,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    elif not quiet:
        p = subprocess.run(args, cwd=context.cwd, env=context.environ, text=True)
    else:
        with open("/dev/null", "w") as f:
            p = subprocess.run(
                args,
                cwd=context.cwd,
                env=context.environ,
                stdout=f,
                stderr=f,
                text=True,
            )

    if p.returncode != 0:
        print(f"{context.task_name}: process failed with {p.returncode}.")
        print("path:", context.cwd)
        print("args:", " ".join(repr(i) for i in args))
        import traceback

        traceback.print_stack()
        sys.exit(1)

    return p.stdout if capture else None


class CommandResult:
    """Stores the result of a single command execution."""

    def __init__(self, command_str: str, future: Future[tuple[str, int]]):
        self.command_str = command_str
        self.future = future
        self.output: str = ""
        self.code: int = 0
        self.done: bool = False

    def report(self):
        print("-" * 78)
        print(self.command_str)
        print()
        print(self.output)

        if self.code != 0:
            print()
            print(f"Process failed with {self.code}.")


class RunGroup:
    def __init__(self, context: Context, wait_all: bool = True):
        self.executor = ThreadPoolExecutor()
        self.context = context
        self.futures: list[CommandResult] = []
        self.wait_all = wait_all

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is not None:
            return

        # If there are no tasks to do, exit early
        if not next(not f.done for f in self.futures):
            return

        futures = [f.future for f in self.futures]
        total = len(futures)
        completed = 0
        failed = 0

        stderr = sys.stderr
        if stderr is None:
            stderr = open(os.devnull, "w")

        spinner_chars = "|/-\\"
        spinner_i = 0
        last_write_len = 0
        interrupted = False

        while futures:
            try:
                future = next(as_completed(futures, 0.1))
                cmd_result = next(f for f in self.futures if f.future == future)
                futures.remove(future)

                # Clean last spinner output
                print(f"\r{' ' * last_write_len}\r", end="", file=stderr)

                cmd_result.output, cmd_result.code = future.result()
                cmd_result.done = True
                cmd_result.report()

                if cmd_result.code == 0:
                    completed += 1
                else:
                    failed += 1

            except TimeoutError:
                pass

            except KeyboardInterrupt:
                interrupted = True

            # Update spinner output after new report or timeout
            spinner_i = (spinner_i + 1) % len(spinner_chars)
            failed_str = f" ({failed} failed)" if failed else ""
            out_text = f"Run group working... {spinner_chars[spinner_i]} {completed}/{total}{failed_str}"
            print(f"\r{out_text}", end="", file=stderr)
            stderr.flush()
            last_write_len = len(out_text)

            if not self.wait_all and failed > 0:
                break

            if interrupted:
                break

        if interrupted:
            self.executor.shutdown(wait=False, cancel_futures=True)
            print("\nRun group interrupted.")
            raise KeyboardInterrupt

        # Clear the spinner line before exiting
        print(f"\r{' ' * last_write_len}\r", end="", file=stderr)
        stderr.flush()

        if failed > 0:
            if self.wait_all:
                print(f"\n{failed} tasks failed.")

                for result in (r for r in self.futures if r.code):
                    result.report()

            sys.exit(1)

    def _execute_command(self, command: list[str], cwd: str, env: dict):
        process = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            check=False,
        )
        return process.stdout, process.returncode

    def run(self, command: str):
        command = self.context.expand(command)
        cmd_env = self.context.environ.copy()
        future = self.executor.submit(
            self._execute_command,
            shlex.split(command),
            str(self.context.cwd),
            cmd_env,
        )
        self.futures.append(CommandResult(command, future))
