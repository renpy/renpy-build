from renpybuild.context import Context
from renpybuild.task import task

# The date of the build of ANGLE to use, from https://github.com/mmozeiko/build-angle/releases . This build
# is ANGLE 2.1.29766 (git hash 63ca6dbc76b6), with only the D3D11 backend. See tars/README.rst.
version = "2026-12-06"

# Maps the Ren'Py architecture name to the one used in the build-angle zip file names.
angle_archs = {
    "x86_64": "x64",
}


@task(kind="arch", platforms="windows", always=True)
def install(c: Context):
    c.var("version", version)
    c.var("angle_arch", angle_archs[c.arch])
    c.var("angle_zip", "angle-{{ angle_arch }}-{{ version }}.zip")

    if not c.path("{{ tars }}/{{ angle_zip }}").exists():
        raise RuntimeError(c.expand("Missing {{ tars }}/{{ angle_zip }}. See tars/README.rst."))

    c.run("install -d {{ dlpa }}")
    c.run("""
        unzip -o -j {{ tars }}/{{ angle_zip }}
        angle-{{ angle_arch }}/bin/libEGL.dll angle-{{ angle_arch }}/bin/libGLESv2.dll
        -d {{ dlpa }}
        """)
