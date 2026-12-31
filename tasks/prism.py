from renpybuild.context import Context
from renpybuild.task import task

# The Prism library's file name on each platform that install handles.
LIBRARIES: dict[str, str] = {
    "linux": "libprism.so",
    "windows": "prism.dll",
}


@task(kind="host", platforms="linux,windows,mac")
def download(c: Context):
    """
    Downloads the Prism libraries for every desktop target into {{ host }}/prism, using the script that ships
    with Ren'Py. This runs once, so that later builds work offline and keep the same Prism release; the install
    tasks copy the libraries into Ren'Py on every build.
    """

    c.chdir("{{ renpy }}")
    c.run("python scripts/fetch_prism.py --dest {{ host }}/prism")


@task(kind="arch", platforms="linux,windows", always=True)
def install(c: Context):
    """
    Copies the downloaded Prism library for this platform and architecture into Ren'Py's library directory.
    """

    c.var("library", LIBRARIES[c.platform])

    c.run("install -d {{ dlpa }}")
    c.run("install {{ host }}/prism/py3-{{ platform }}-{{ arch }}/{{ library }} {{ dlpa }}")


@task(kind="platform", platforms="mac", always=True)
def install_mac(c: Context):
    """
    Copies the downloaded universal Prism library into Ren'Py's library directory and into renpy.app.
    """

    c.var("acm", "{{ renpy }}/renpy.app/Contents/MacOS")

    c.run("install -d {{ dlpa }}")
    c.run("install -d {{ acm }}")

    c.run("install {{ host }}/prism/py3-mac-universal/libprism.dylib {{ dlpa }}")
    c.run("install {{ host }}/prism/py3-mac-universal/libprism.dylib {{ acm }}")
