from renpybuild.context import Context
from renpybuild.task import task


@task(kind="host", platforms="all", always=True)
def unpack_hostpython(c: Context):
    """
    Unpacks the prebuilt Python that runs on the build machine, and makes it available as {{ host }}/bin/python3.
    It compiles the standard library to .pyc files and installs the pure-Python packages Ren'Py ships, so it
    has to be the same version as the Python of every target.
    """

    def discard_packages():
        # The packages were installed by, and compiled for, the previous host Python.
        c.rmtree("{{ host }}/renpy-site")

    c.unpack_prebuilt("host", "{{ tmp }}/prebuilt/host", on_change=discard_packages)

    c.run("install -d {{ host }}/bin")
    c.run("ln -sfn {{ tmp }}/prebuilt/host/python/bin/{{ pythonver }} {{ host }}/bin/python3")
    c.run("ln -sfn {{ tmp }}/prebuilt/host/python/bin/{{ pythonver }} {{ host }}/bin/{{ pythonver }}")
