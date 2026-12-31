from renpybuild.context import Context
from renpybuild.task import task


@task(kind="arch", platforms="windows", always=True)
def install(c: Context):
    """
    Copies the prebuilt 7-Zip self-extractor stub into the Ren'Py directory.
    """

    c.run("install {{ prebuilt }}/7z.sfx {{ renpy }}")
