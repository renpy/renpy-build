from renpybuild import prebuilt
from renpybuild.context import Context
from renpybuild.task import task

version = "1.3.1"


@task()
def unpack(c: Context):
    if not prebuilt.builds_library("zlib", c.platform, c.arch):
        return

    c.clean()

    c.var("version", version)
    c.run("tar xzf {{source}}/zlib-{{version}}.tar.gz")


@task()
def build(c: Context):
    if not prebuilt.builds_library("zlib", c.platform, c.arch):
        return

    c.var("version", version)
    c.chdir("zlib-{{version}}")
    c.run("{{configure}} {{ configure_cross }} --static --prefix={{install}}")
    c.run("{{ make }}")
    c.run("make install")


@task(platforms="web")
def build_web(c: Context):
    c.run("embuilder build zlib")
