"""Exceptions raised by the biolog core. The CLI turns these into error messages."""


class BiologError(Exception):
    """Base class for every error biolog reports to the user."""


class ConfigError(BiologError):
    """The config file is missing, unreadable or invalid."""


class ManifestError(BiologError):
    """A dataset manifest (`biolog.yaml`) is unreadable or invalid."""


class SchemaError(BiologError):
    """The database schema is from a newer biolog than this one."""


class IngestError(BiologError):
    """A dataset could not be ingested. Nothing was registered."""
