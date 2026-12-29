# Stub in just enough of the sysconfig module to make pydoc run, and for the standard library modules that
# ask it for a configuration variable (ctypes on Android, and zoneinfo).

import sys, os

PLATLIB = os.path.dirname(os.path.abspath(sys.executable))
PURELIB = os.path.dirname(os.path.abspath(__file__))


def get_path(name, scheme=None, vars=None, expand=None):
    if name in ["stdlib", "purelib", "data"]:
        return PURELIB

    if name in ["platstdlib", "platlib", "scripts"]:
        return PLATLIB

    raise ValueError(f"Ren'Py does not understand what to do with {name!r}.")


def get_config_vars(*args):
    """
    Returns the few configuration variables Ren'Py's Python can report: with no arguments as a dictionary,
    otherwise as a list of the values of the named variables, with None for each one that isn't known.
    """

    config_vars = {}

    if sys.platform == "android":
        # ctypes loads the Python library by this name, to provide ctypes.pythonapi.
        config_vars["LDLIBRARY"] = "libpython%d.%d.so" % sys.version_info[:2]

    if args:
        return [config_vars.get(name) for name in args]

    return config_vars


def get_config_var(name):
    """Returns the value of the configuration variable `name`, or None if it isn't known, as sysconfig does."""

    return get_config_vars().get(name)
