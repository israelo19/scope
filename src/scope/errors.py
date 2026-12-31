"""The one error type that reaches the user."""


class ScopeError(Exception):
    """A failure to show the user as one plain sentence, without a traceback."""
