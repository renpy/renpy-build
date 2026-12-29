from renpybuild import prebuilt
from renpybuild.context import Context
from renpybuild.task import task

version = "1.3.1"


@task(always=True)
def prune(c: Context):
    """
    Removes the libraries and headers this target no longer builds, which an earlier build may have installed, and
    makes the tasks that were configured against them run again. This runs before anything is compiled or linked
    against the target's install directory.
    """

    install = c.path("{{ install }}")
    complete = c.path("{{ tmp }}/complete")

    present = [i for i in prebuilt.obsolete_library_files(c.platform, c.arch) if (install / i).exists()]
    markers = [i.name for i in complete.iterdir()] if complete.is_dir() else []

    # The markers go first: if this is interrupted, the files are still there to cause the same removal again.
    for name in prebuilt.dependents_to_rebuild(c.platform, c.arch, present, markers):
        (complete / name).unlink(missing_ok=True)

    for relative in present:
        path = install / relative

        if path.is_dir():
            c.rmtree(str(path))
        else:
            path.unlink(missing_ok=True)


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
