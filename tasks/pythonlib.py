from renpybuild import prebuilt
from renpybuild.context import Context
from renpybuild.task import task

from pathlib import Path
import shutil
import re


PY3_MODULES = """
asyncio/
collections/
concurrent/
ctypes/
email/
encodings/
html/
http/
importlib/
json/
logging/
multiprocessing/
zoneinfo/
xml/
compression/

abc
annotationlib
_ast_unparse
_pydatetime
profiling/__init__
profiling/tracing/
_android_support
_apple_support
_colorize
_ios_support
_opcode_metadata
_py_warnings
_pylong
argparse
ast
base64
bisect
bz2
calendar
cmd
code
codecs
codeop
_collections_abc
colorsys
_compat_pickle
compileall
configparser
contextlib
contextvars
copy
copyreg
cProfile
csv
dataclasses
datetime
decimal
difflib
dis
doctest
enum
filecmp
fileinput
fnmatch
fractions
ftplib
functools
__future__
genericpath
getopt
getpass
gettext
glob
graphlib
gzip
hashlib
heapq
hmac
imaplib
inspect
io
ipaddress
keyword
linecache
locale
lzma
_markupbase
mimetypes
modulefinder
netrc
ntpath
nturl2path
numbers
opcode
operator
optparse
os
_osx_support
pathlib/
pdb
pickle
pickletools
pkgutil
platform
plistlib
poplib
posixpath
pprint
profile
pstats
pty
_py_abc
pyclbr
py_compile
_pydecimal
pydoc
_pyio
queue
quopri
random
re/
reprlib
rlcompleter
runpy
sched
secrets
selectors
shelve
shlex
shutil
signal
_sitebuiltins
site
socket
socketserver
ssl
stat
statistics
string/
stringprep
_strptime
struct
subprocess
symtable
tabnanny
tarfile
tempfile
textwrap
this
threading
_threading_local
timeit
token
tokenize
traceback
trace
tracemalloc
tty
types
typing
uuid
warnings
wave
weakref
_weakrefset
webbrowser
zipapp
zipfile/
zipimport

socks

android/
certifi/
charset_normalizer/
future/
idna/
past/
iossupport
six

requests/
rsa/
pyasn1/
urllib3/

urllib/

websockets/

zoneinfo/

jnius/
pyobjus/

pefile
ordlookup/

steamapi

brotli

truststore/
"""


def install_calendar(c: Context, lib: Path, dist: Path):
    """
    Compiles a patched copy of the calendar module of the standard library in `lib` into `dist`, replacing the
    unpatched one. `lib` is not changed, as it may be an unpacked archive that later builds use again.

    Without the patch, importing calendar, and so requests and _strptime, fails under Wine.
    """

    c.clean()
    c.copy(str(lib / "calendar.py"), "{{ build }}/calendar.py")
    c.patch("python-calendar-strftime.diff")
    c.compile("{{ build }}/calendar.py")
    c.copy("{{ build }}/calendar.pyc", str(dist / "calendar.pyc"))


def build_stdlib(c: Context, search: list[Path], dist: Path, strict: bool):
    """
    Fills the directory `dist` with the .pyc files of the modules PY3_MODULES allows, taken from the directories
    in `search`, and with Ren'Py's sitecustomize and sysconfig modules and certifi's certificates. `dist` must be
    empty. The first directory in `search` must be the standard library, which calendar is patched from. If
    `strict`, a rule that matches no module is an error, since it means a module Ren'Py expects to ship was not
    found.
    """

    rules = set(PY3_MODULES.split())
    used_rules = set()

    for base in search:
        c.compile(base)

        for fn in base.glob(c.expand("**/*.cpython-{{ pycver }}.pyc")):
            short = str(fn.relative_to(base))
            short = short.replace("__pycache__/", "")
            short = re.sub(r"\.cpython-.*.pyc$", "", short)

            matched = False

            for i in rules:
                if i[-1] == "/":
                    if short.startswith(i):
                        used_rules.add(i)
                        matched = True
                else:
                    if short == i:
                        used_rules.add(i)
                        matched = True

            if matched:
                dest = dist / (short + ".pyc")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(fn, dest)

    if not c.path("{{host}}/steam/sdk").exists():
        used_rules.add("steamapi")

    if strict and (rules - used_rules):
        raise Exception(f"Unused rules: {rules - used_rules}")

    install_calendar(c, search[0], dist)

    c.var("stdlib_dist", dist)

    c.copy("{{ runtime }}/sitecustomize.py", "{{ stdlib_dist }}/sitecustomize.py")

    import socket

    with open(dist / "sitecustomize.py", "a") as f:
        f.write("\n")
        f.write("import site\n")
        if socket.gethostname() == "eileen":
            f.write("site.renpy_build_official = True\n")

    c.compile("{{ stdlib_dist }}/sitecustomize.py")
    c.unlink("{{ stdlib_dist }}/sitecustomize.py")

    c.copy("{{ runtime }}/sysconfig.py", "{{ stdlib_dist }}/sysconfig.py")
    c.compile("{{ stdlib_dist }}/sysconfig.py")
    c.unlink("{{ stdlib_dist }}/sysconfig.py")


@task(kind="host", always=True)
def python3(c: Context):
    """
    Builds the one copy of the Python standard library, and of the pure-Python packages Ren'Py ships, that every
    platform except web uses. It comes from the host Python, which has the same version as each target's.

    The new copy is built beside the old one and swapped in at the end, so an interrupted build never leaves a
    partial library in place.
    """

    search = [
        c.path("{{ tmp }}/prebuilt/host/python/lib/{{ pythonver }}"),
        c.path("{{ host }}/renpy-site"),
        c.path("{{ pytmp }}/pyjnius"),
        c.path("{{ pytmp }}/pyobjus"),
        c.path("{{ pytmp }}/steam"),
        c.path("{{ source }}/brotli"),
    ]

    final = c.path("{{ distlib }}/{{ pythonver }}")
    new = final.with_name(final.name + ".new")

    c.rmtree(str(final.with_name(final.name + ".old")))
    c.clean(str(new))

    build_stdlib(c, search, new, strict=True)

    c.copy("{{ host }}/renpy-site/certifi/cacert.pem", str(new / "certifi" / "cacert.pem"))

    prebuilt.swap_directory(new, final)


@task(kind="platform", platforms="web", always=True)
def python3_web(c: Context):
    """
    Builds the standard library for web, from the Python compiled for it. It goes into the web runtime's data
    file, not into the shared copy.
    """

    # Remove stdlib packages which include non-compilable code.
    c.rmtree("{{ install }}/lib/{{ pythonver }}/test")
    c.rmtree("{{ install }}/lib/{{ pythonver }}/lib2to3")

    search = [
        c.path("{{ install }}/lib/{{ pythonver }}"),
        c.path("{{ host }}/renpy-site"),
        c.path("{{ source }}/brotli"),
    ]

    # Everything in {{ distlib }} goes into the runtime's data file, so the standard library of another Python
    # version that an earlier build left there must go.
    c.clean("{{ distlib }}")

    dist = c.path("{{ distlib }}/{{ pythonver }}")

    build_stdlib(c, search, dist, strict=False)

    (dist / "lib-dynload").mkdir()
    with open(dist / "lib-dynload" / "empty.txt", "w") as f:
        f.write("lib-dynload needs to exist to stop an exec_prefix error.\n")

    c.copy("{{ host }}/renpy-site/certifi/cacert.pem", str(dist / "certifi" / "cacert.pem"))
