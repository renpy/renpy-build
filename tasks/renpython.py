from renpybuild.context import Context
from renpybuild.task import task

from renpybuild import prebuilt

from .python3 import install_files


@task(kind="arch", always=True)
def clean(c: Context):
    c.clean()


@task(kind="arch", always=True)
def build(c: Context):

    c.run("""
    {{ CC }} {{ CFLAGS }}

    -DRENPY_PLATFORM_NAME=\\"{{ c.platform }}\\"
    -DRENPY_ARCH_NAME=\\"{{ c.arch }}\\"
    -DPYTHONVER=\\"{{ pythonver }}\\"
    -DPYCVER=\\"{{ pycver }}\\"
    -D{{ c.platform|upper }}

    -c -o librenpython.o
    {{ runtime }}/librenpython.c
    """)


@task(kind="arch", always=True, platforms="android")
def build_android(c: Context):

    c.run("""
    {{ CC }} {{ CFLAGS }}

    -DRENPY_PLATFORM_NAME=\\"{{ c.platform }}\\"
    -DRENPY_ARCH_NAME=\\"{{ c.arch }}\\"
    -DPYTHONVER=\\"{{ pythonver }}\\"
    -DPYCVER=\\"{{ pycver }}\\"

    -c -o librenpython_android.o
    {{ runtime }}/librenpython_android.c
    """)


@task(kind="arch", always=True, platforms="linux")
def link_linux(c: Context):

    # -z defs makes a symbol that nothing linked here provides an error. Python and the libraries its modules
    # use are no longer linked statically, so a library that still expects one of them would otherwise only fail
    # when the missing function is first called.
    c.run("""
    {{ CXX }} {{ LDFLAGS }}
    -shared
    -static-libstdc++
    -Wl,-Bsymbolic
    -Wl,-z,defs
    -Wl,--version-script={{ runtime }}/librenpython.map
    -Wl,-rpath -Wl,$ORIGIN

    -o librenpython.so
    librenpython.o

    -lrenpy
    -l{{ pythonver }}

    -lassimp

    -lavformat
    -lavcodec
    -lswscale
    -lswresample
    -lavutil

    -lSDL3_image
    -lSDL3
    -lavif
    -ldav1d
    -lyuv
    -ljpeg
    -lpng
    -lwebp
    -lwebpmux
    -lwebpdemux
    -lsharpyuv
    -lfribidi
    -lharfbuzz
    -lbrotlidec
    -lbrotlicommon
    -lfreetype
    -ldl
    -lz
    -lpthread
    -lm
    """)

    c.run("""
    {{ CC }} {{ CDFLAGS }} {{ LDFLAGS }}
    -o python
    {{ runtime }}/renpython_posix.c

    librenpython.so
    -Wl,-rpath -Wl,$ORIGIN
    """)

    c.run("""
    {{ CC }} {{ CDFLAGS }} {{ LDFLAGS }}
    -o renpy
    {{ runtime }}/launcher_posix.c

    librenpython.so
    -Wl,-rpath -Wl,$ORIGIN
    """)

    if not c.args.nostrip:
        c.run("""{{ STRIP }} --strip-unneeded librenpython.so python renpy""")

    # The shared libpython and the extension modules, which are already stripped.
    pydist = c.path("{{ install }}/pydist")
    install_files(c.path("{{ dlpa }}"), {i.name: i for i in pydist.iterdir()})

    c.run("""install librenpython.so {{ dlpa }}""")
    c.run("""install python {{ dlpa }}/python""")
    c.run("""install python {{ dlpa }}/pythonw""")
    c.run("""install renpy {{ dlpa }}/renpy""")


@task(kind="arch", always=True, platforms="android")
def link_android(c: Context):
    """
    Links Ren'Py's library against the shared libpython, and installs both, with the rest of Python's native
    files, in rapt's jniLibs directory for this ABI.
    """

    c.run("""
    {{ CXX }} {{ LDFLAGS }}
    -shared
    -static-libstdc++
    -Wl,-Bsymbolic
    -Wl,--no-undefined

    -o librenpython.so
    librenpython_android.o

    -lrenpy
    -l{{ pythonver }}

    -lassimp

    -lavformat
    -lavcodec
    -lswscale
    -lswresample
    -lavutil

    -lSDL3_image
    -lSDL3

    -lGLESv1_CM
    -lGLESv2

    -lOpenSLES

    -lavif
    -ldav1d
    -lyuv
    -ljpeg
    -lpng
    -lwebp
    -lwebpmux
    -lwebpdemux
    -lsharpyuv
    -lharfbuzz
    -lbrotlidec
    -lbrotlicommon
    -lfribidi
    -lfreetype
    -ldl
    -lz
    -lm

    -llog
    -landroid
    """)

    # Python's library, the libraries it loads and the extension modules, under their libpymod_ names. The
    # copies in the APK are stripped; the originals are kept for symbolicating crashes.
    pydist = c.path("{{ install }}/pydist")
    python_files = {i.name: i for i in pydist.iterdir()}

    c.clean("{{ build }}/stripped")

    for name, path in python_files.items():
        if c.args.nostrip:
            c.copy(str(path), "{{ build }}/stripped/" + name)
        else:
            c.run("{{ STRIP }} --strip-unneeded -o {{ build }}/stripped/{{ name }} {{ path }}", name=name, path=path)

    stripped = {name: c.path("{{ build }}/stripped") / name for name in python_files}

    install_files(c.path("{{ jni_unstripped }}"), python_files)
    c.run("install librenpython.so {{ jni_unstripped }}")

    if not c.args.nostrip:
        c.run("""{{ STRIP }} --strip-unneeded librenpython.so""")

    install_files(c.path("{{ jniLibs }}"), stripped)
    c.run("install librenpython.so {{ jniLibs }}")


@task(kind="arch", always=True, platforms="mac")
def link_mac(c: Context):
    """
    Links this architecture's library and launchers and puts them in {{ install }}/mac, with a stamp naming the
    Python they were linked against. The stamp is removed first (the prebuilt task already removes it before it
    replaces the Python files) and written last, so that lipo_mac only merges a slice whose Python files and link
    are both from the current Python.
    """

    target = f"{c.platform}-{c.arch}"
    stamp = c.path("{{ install }}/mac") / prebuilt.MAC_SLICE_STAMP
    stamp.unlink(missing_ok=True)

    c.run("""
    {{ CXX }} {{ LDFLAGS }}
    -shared
    -static-libstdc++
    -o librenpython.dylib
    -install_name @executable_path/librenpython.dylib
    -Wl,-rpath,@executable_path
    -Wl,-rpath,@loader_path
    -v
    librenpython.o

    -lrenpy
    -l{{ pythonver }}

    -lassimp

    -lavformat
    -lavcodec
    -lswscale
    -lswresample
    -lavutil

    -lSDL3_image
    -lSDL3
    -lavif
    -ldav1d
    -lyuv
    -ljpeg
    -lpng
    -lwebp
    -lwebpmux
    -lwebpdemux
    -lsharpyuv
    -lharfbuzz
    -lbrotlidec
    -lbrotlicommon
    -lfribidi
    -lfreetype
    -lffi
    -lz
    -lm

    -liconv
    -Wl,-weak_framework,UniformTypeIdentifiers
    -Wl,-framework,Metal
    -Wl,-framework,QuartzCore
    -Wl,-framework,CoreAudio
    -Wl,-framework,AudioToolbox
    -Wl,-framework,ForceFeedback
    -Wl,-framework,GameController
    -Wl,-framework,CoreHaptics
    -lobjc
    -Wl,-framework,CoreVideo
    -Wl,-framework,Cocoa
    -Wl,-framework,Carbon
    -Wl,-framework,IOKit
    -Wl,-framework,SystemConfiguration
    -Wl,-framework,CoreFoundation
    """)

    c.run("""
    {{ CC }} {{ CDFLAGS }} {{ LDFLAGS }}
    -o python
    {{ runtime }}/renpython_posix.c

    librenpython.dylib
    -Wl,-rpath,@executable_path
    """)

    c.run("""
    {{ CC }} {{ CDFLAGS }} {{ LDFLAGS }}
    -o renpy
    {{ runtime }}/launcher_posix.c

    librenpython.dylib
    -Wl,-rpath,@executable_path
    """)

    # Striping breaks the code signatures on arm64 mac, so don't strip there.
    if not c.args.nostrip and not c.arch == "arm64":
        c.run("""{{ STRIP }} -S librenpython.dylib python renpy""")

    c.run("""install -d {{ install }}/mac""")
    c.run("""install librenpython.dylib {{ install }}/mac""")
    c.run("""install python {{ install }}/mac/python""")
    c.run("""install python {{ install }}/mac/pythonw""")
    c.run("""install renpy {{ install }}/mac/renpy""")

    stamp.write_text(prebuilt.stamp_for(prebuilt.ARCHIVES[target], prebuilt.WANTED_EXTENSIONS[target]))


@task(kind="platform", platforms="mac", always=True)
def lipo_mac(c: Context):
    """
    Merges the two architectures' libraries, launchers, libpython and extension modules into universal files, and
    installs them in {{ dlpa }} and the app bundle. Both architectures must have been linked against the current
    Python and hold the same Python files, or the universal files would mix Python versions or lack an
    architecture.
    """

    slices = {}

    for arch in ("x86_64", "arm64"):
        target = "mac-" + arch
        install = c.path("{{ tmp }}/install." + target)
        stamp = prebuilt.read_stamp(install / "mac" / prebuilt.MAC_SLICE_STAMP)

        if prebuilt.needs_unpack(stamp, prebuilt.ARCHIVES[target], prebuilt.WANTED_EXTENSIONS[target]):
            raise SystemExit(
                f"{c.task_name}: {target} has not been built against the current Python. "
                "Build both macOS architectures."
            )

        pydist = install / "pydist"

        if not pydist.is_dir():
            raise SystemExit(f"{c.task_name}: {target} has no Python files. Build both macOS architectures.")

        slices[arch] = [i.name for i in pydist.iterdir()]

    try:
        python_files = prebuilt.pair_for_lipo(slices["x86_64"], slices["arm64"])
    except prebuilt.PrebuiltError as e:
        raise SystemExit(f"{c.task_name}: {e}")

    c.var("ac", "{{ renpy }}/renpy.app/Contents")
    c.var("acm", "{{ renpy }}/renpy.app/Contents/MacOS")

    c.run("""install -d {{ dlpa }}""")
    c.run("""install -d {{ acm }}""")

    c.run("""install -d {{ ac }}/Resources""")
    c.run("""install {{ runtime }}/Info.plist {{ ac }}""")
    c.run("""install {{ runtime }}/icon.icns {{ ac }}/Resources""")

    def lipo(fn, directory="mac"):
        c.var("fn", fn)
        c.var("directory", directory)
        c.run("""
            {{ lipo }} -create
            -output {{ build }}/universal/{{ fn }}
            {{tmp}}/install.mac-x86_64/{{ directory }}/{{fn}}
            {{tmp}}/install.mac-arm64/{{ directory }}/{{fn}}
            """)

    c.clean("{{ build }}/universal")

    for fn in ("librenpython.dylib", "python", "pythonw", "renpy"):
        lipo(fn)

    for fn in python_files:
        lipo(fn, "pydist")

    universal = c.path("{{ build }}/universal")
    files = {i.name: i for i in universal.iterdir()}

    install_files(c.path("{{ dlpa }}"), files)
    install_files(c.path("{{ acm }}"), files)


def fix_pe(c: Context, fn):
    """
    Sets the PE file characteristics to mark the relocations as stripped.
    """

    import sys

    print(sys.executable, sys.path)

    fn = str(c.path(fn))

    with open(c.path("fix_pe.py"), "w") as f:
        f.write("""\
import sys
print(sys.executable, sys.path)

import pefile
import sys

fn = sys.argv[1]

pe = pefile.PE(fn)
pe.FILE_HEADER.Characteristics = pe.FILE_HEADER.Characteristics | pefile.IMAGE_CHARACTERISTICS["IMAGE_FILE_RELOCS_STRIPPED"]
pe.OPTIONAL_HEADER.CheckSum = pe.generate_checksum()
pe.OPTIONAL_HEADER.SizeOfStackReserve=0x800000
pe.write(fn)
""")

    # pefile is one of the packages installed for the host Python.
    c.env("PYTHONPATH", "{{ host }}/renpy-site")
    c.run("""{{ hostpython }} fix_pe.py """ + fn)


@task(kind="arch", always=True, platforms="windows")
def link_windows(c: Context):

    c.run("""
    {{ CXX }} {{ LDFLAGS }}
    -shared
    -static-libstdc++
    -o librenpython.dll
    librenpython.o

    -lrenpy

    -lfribidi

    {{install}}/lib/python{{ pycver }}.lib

    -lassimp
    {{cross}}/llvm-mingw/{{host_platform}}/lib/libunwind.a

    -lavformat
    -lavcodec
    -lswscale
    -lswresample
    -lavutil

    -lSDL3_image
    -lSDL3
    -lopengl32
    -lavif
    -ldav1d
    -lyuv
    -ljpeg
    -lpng16
    -lwebp
    -lwebpmux
    -lwebpdemux
    -lsharpyuv
    -lharfbuzz
    -lbrotlidec
    -lbrotlicommon
    -lfreetype
    -lbcrypt
    -lz
    -lm
    -lpthread
    -lws2_32
    -liphlpapi

    -ldinput8
    -ldxguid
    -ldxerr8
    -luser32
    -lgdi32
    -lwinmm
    -limm32
    -lcomdlg32
    -lole32
    -loleaut32
    -lshell32
    -lshlwapi
    -lsetupapi
    -lversion
    -luuid
    -lcrypt32

    -Wl,--export-all-symbols
    """)

    c.run("{{ WINDRES }} {{ runtime }}/renpy_resources.rc renpy_resources.o")

    for expansion in (
        ("-mconsole -DRENPY_CONSOLE -o python.exe {{ runtime }}/renpython_win.c"),
        ("-mwindows -o pythonw.exe {{ runtime }}/renpython_win.c"),
        ("-mwindows -o renpy.exe {{ runtime }}/launcher_win.c"),
    ):
        c.var("expansion", expansion)
        c.run("""
        {{ CC }} {{ CDFLAGS }} {{ LDFLAGS }}
        -DRENPY_PLATFORM_NAME=\\"{{ c.platform }}\\" -DRENPY_ARCH_NAME=\\"{{ c.arch }}\\"
        {{ expansion }}
        {{ runtime }}/windows.c
        renpy_resources.o
        librenpython.dll
        -Wl,--delayload=librenpython.dll
        """)

    if not c.args.nostrip:
        c.run("""{{ STRIP }} --strip-unneeded librenpython.dll python.exe pythonw.exe renpy.exe""")
        c.run("""{{ STRIP }} -R .reloc python.exe pythonw.exe renpy.exe""")

    fix_pe(c, "python.exe")
    fix_pe(c, "pythonw.exe")
    fix_pe(c, "renpy.exe")

    # Python's DLL, the DLLs it loads, and the extension modules. They are already stripped, and are signed.
    pydist = c.path("{{ install }}/pydist")
    install_files(c.path("{{ dlpa }}"), {i.name: i for i in pydist.iterdir()})

    c.run("""install librenpython.dll python.exe pythonw.exe {{ dlpa }}""")
    c.run("""install renpy.exe {{ dlpa }}/renpy.exe""")

    if c.arch == "x86_64":
        c.copy("{{cross}}/llvm-mingw/x86_64-w64-mingw32/bin/libwinpthread-1.dll", "{{ dlpa }}/libwinpthread-1.dll")
        c.copy(
            "{{cross}}/llvm-mingw/x86_64-w64-mingw32/share/mingw32/COPYING.winpthreads.txt",
            "{{ dlpa }}/libwinpthread-1.txt",
        )

        c.run("""install renpy.exe {{ renpy }}/renpy.exe""")


@task(kind="arch", always=True, platforms="ios")
def link_ios(c: Context):
    """
    Archives Ren'Py's runtime for this architecture, and records that the architecture's libraries were compiled
    against the current Python. renios's lipo_all only merges architectures with that record.
    """

    c.unlink("librenpython.a")
    c.run("""{{ AR }} --format=darwin -r librenpython.a librenpython.o""")
    c.run("""install -d {{install}}/lib""")
    c.run("""install librenpython.a {{ install }}/lib""")

    stamp = c.path("{{ install }}") / prebuilt.IOS_SLICE_STAMP
    stamp.write_text(prebuilt.stamp_for(prebuilt.ARCHIVES["ios"], prebuilt.IOS_EXTENSIONS))


@task(kind="arch", platforms="web", always=True)
def clean_web(c: Context):
    c.clean()


@task(kind="arch", platforms="web", always=True)
def build_web(c: Context):

    c.run("""
    {{ CC }} {{ CFLAGS }}

    -DRENPY_PLATFORM_NAME=\\"{{ c.platform }}\\"
    -DRENPY_ARCH_NAME=\\"{{ c.arch }}\\"
    -DPYTHONVER=\\"{{ pythonver }}\\"
    -DPYCVER=\\"{{ pycver }}\\"
    -D{{ c.platform|upper }}

    -c -o librenpython.o
    {{ runtime }}/librenpython.c
    """)

    c.run("""
    {{ CC }} {{ CFLAGS }}

    -DRENPY_PLATFORM_NAME=\\"{{ c.platform }}\\"
    -DRENPY_ARCH_NAME=\\"{{ c.arch }}\\"
    -DPYTHONVER=\\"{{ pythonver }}\\"
    -DPYCVER=\\"{{ pycver }}\\"
    -D{{ c.platform|upper }}

    -c -o launcher.o
    {{ runtime }}/launcher_posix.c
    """)


@task(kind="arch", platforms="web", always=True)
def link_web(c: Context):

    debug_asyncify = False

    try:
        async_args = prebuilt.web_link_args(c.args.web_async, prebuilt.web_asyncify_only())
        pre_js = c.path("{{ runtime }}/web/renpy-pre.js").read_text()
        pre_js = prebuilt.fill_web_async(pre_js, c.args.web_async)
    except prebuilt.PrebuiltError as e:
        raise SystemExit(f"{c.task_name}: {e}")

    # The libraries Python's build makes for its own modules, which libpython does not include.
    python_libraries = sorted(c.path("{{ install }}/lib/{{ pythonver }}-static").glob("*.a"))

    if not python_libraries:
        raise SystemExit(f"{c.task_name}: {c.expand('{{ install }}/lib/{{ pythonver }}-static')} holds no libraries.")

    # libpng, libjpeg, bzip2 and zlib are emscripten's ports, linked by the -sUSE_ settings in LDFLAGS. Naming
    # them with -l would pick the default libpng, which can't be linked in a mode with WebAssembly longjmp.
    c.run(
        """
    {{ CXX }} {{ LDFLAGS }}

    {{ web_exception_flags }}

    {% if debug_asyncify %}
    -g2 -gsource-map --source-map-base ./
    {% else %}
    -g0
    {% endif %}

    -o renpy.html
    librenpython.o
    launcher.o

    -l{{ pythonver }}
    {% for i in python_libraries %}
    {{ i }}
    {% endfor %}

    -lrenpy

    -lassimp

    -lavformat
    -lavcodec
    -lswscale
    -lswresample
    -lavutil
    -lSDL3_image
    -lSDL3
    -lavif
    -ldav1d
    -lyuv
    -lwebp
    -lwebpmux
    -lwebpdemux
    -lsharpyuv
    -lharfbuzz
    -lbrotlidec
    -lbrotlicommon
    -lfribidi
    -lfreetype
    -llzma
    -lm

    -lidbfs.js

    --preload-file {{ dist }}@/

    -sFULL_ES2=1
    -sFULL_ES3=1
    -sMAX_WEBGL_VERSION=2
    --emit-symbol-map

    -sFILESYSTEM=1
    -sEXPORTED_RUNTIME_METHODS=['stackTrace','FS','ccall','callMain']

    {% for i in async_args %}
    "{{ i }}"
    {% endfor %}
    -sINITIAL_MEMORY=192MB
    -sALLOW_MEMORY_GROWTH=1
    -sSTACK_SIZE=1024KB

    -sEXPORTED_FUNCTIONS=['_main','__PyEM_EMSCRIPTEN_TRAMPOLINE_OFFSET']

    -sMINIFY_HTML=0

    --shell-file {{ runtime }}/web/shell.html
    """,
        debug_asyncify=debug_asyncify,
        async_args=async_args,
        python_libraries=python_libraries,
    )

    c.run("""install -d {{ renpy }}/web""")
    c.run("""install renpy.html {{ renpy }}/web/index.html""")
    c.run("""install renpy.html.symbols {{ renpy }}/web/index.html.symbols""")
    c.path("{{ renpy }}/web/renpy-pre.js").write_text(pre_js)
    c.run("""install renpy.js {{ renpy }}/web/renpy.js""")
    c.run("""install renpy.wasm {{ renpy }}/web/renpy.wasm""")
    c.run("""install renpy.data {{ renpy }}/web/renpy.data""")
    c.run("""install {{runtime}}/web/web-presplash.jpg {{ renpy }}/web/web-presplash.jpg""")
    c.run("""install {{runtime}}/web/web-icon.png {{ renpy }}/web/web-icon.png""")
    c.run("""install {{runtime}}/web/manifest.json {{ renpy }}/web/manifest.json""")
    c.run("""install {{runtime}}/web/service-worker.js {{ renpy }}/web/service-worker.js""")

    if debug_asyncify:
        c.run("""install renpy.wasm.map {{ renpy }}/web/renpy.wasm.map""")
