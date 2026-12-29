from renpybuild.context import Context
from renpybuild.task import task


@task(kind="host", always=True)
def iossupport_module(c: Context):
    c.run("""install -d {{ host }}/renpy-site""")
    c.run("""install {{ runtime }}/iossupport.py {{ host }}/renpy-site""")
