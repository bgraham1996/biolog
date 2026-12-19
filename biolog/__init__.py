"""biolog: a registry for biological datasets on disk.

The core library. The CLI (`biolog.cli`) and, later, the read-only API are thin
layers over these modules. Design: `project/design/registry.md`.
"""

__version__ = "0.1.2"


def package_version() -> str:
    """The installed version (package metadata), falling back to `__version__` in a checkout."""
    try:
        from importlib.metadata import version
        return version("biolog")
    except Exception:
        return __version__
