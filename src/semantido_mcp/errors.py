"""Errors that stop the server from starting. Each message says what to fix."""


class StartupError(RuntimeError):
    """The layer can't be served: it didn't load, failed lint, or doesn't match the database."""


class LayerLoadError(StartupError):
    """The models setting doesn't lead to a semantic layer."""
