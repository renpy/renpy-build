from renpybuild.context import Context
from renpybuild.task import task

version = "0.6.2"


@task(kind="arch")
def unpack(c: Context):
    c.clean()

    c.var("version", version)
    c.run("tar xjf {{source}}/zsync-{{version}}.tar.bz2")

    c.run("""cp /usr/share/misc/config.sub zsync-{{version}}/autotools""")


@task(kind="arch", platforms="linux")
def build_linux(c: Context):

    c.var("version", version)
    c.chdir("zsync-{{ version }}")

    c.patch("zsync-no-isastty.diff", p=1)
    c.patch("zsync-compress-5.diff", p=0)
    c.patch("zsync-includes-strings-h.diff")
    c.patch("zsync-clang22-types.diff")

    c.run("""{{configure}} {{ cross_config }} --prefix="{{ install }}" """)
    c.run("""{{ make }}""")


@task(kind="arch", platforms="linux", always=True)
def install_linux(c: Context):
    """
    Copies the zsync binaries that build_linux left in the build directory into Ren'Py's library directory.
    """

    c.var("version", version)
    c.chdir("zsync-{{ version }}")

    c.run("install -d {{ dlpa }}")
    c.run("install zsync zsyncmake {{ dlpa }}")


@task(kind="arch", platforms="mac")
def build_mac(c: Context):

    c.var("version", version)
    c.chdir("zsync-{{ version }}")

    c.patch("zsync-no-isastty.diff", p=1)
    c.patch("zsync-compress-5.diff", p=0)
    c.patch("zsync-includes-strings-h.diff")
    c.patch("zsync-clang22-types.diff")

    c.run("""{{configure}} {{ cross_config }} --prefix="{{ install }}" """)
    c.run("""{{ make }}""")

    c.run("""install -d {{ install }}/mac""")
    c.run("""install zsync zsyncmake {{ install }}/mac""")


@task(kind="platform", platforms="mac", always=True)
def lipo_mac(c: Context):
    """
    Combines the per-architecture zsync binaries into universal ones, in Ren'Py's library directory and in
    renpy.app.
    """

    c.var("ac", "{{ renpy }}/renpy.app/Contents")
    c.var("acm", "{{ renpy }}/renpy.app/Contents/MacOS")

    c.run("""install -d {{ dlpa }}""")
    c.run("""install -d {{ acm }}""")

    def lipo(fn):
        c.var("fn", fn)
        c.run("""
            {{ lipo }} -create
            -output {{ dlpa }}/{{ fn }}
            {{tmp}}/install.mac-x86_64/mac/{{fn}}
            {{tmp}}/install.mac-arm64/mac/{{fn}}
            """)

        c.run("install {{ dlpa }}/{{ fn }} {{ acm }}/{{ fn }}")

    lipo("zsync")
    lipo("zsyncmake")


@task(kind="arch", platforms="windows", always=True)
def install(c: Context):
    """
    Copies the prebuilt Windows zsync binaries into Ren'Py's library directory.
    """

    c.run("install -d {{ dlpa }}")
    c.run("install {{ prebuilt }}/zsync.exe {{ prebuilt}}/zsyncmake.exe {{ dlpa }}")
