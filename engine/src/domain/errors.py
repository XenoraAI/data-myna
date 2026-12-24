"""Errors carry a code the UI can branch on, a message for people and an optional hint."""


class ConnectorError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint


class ConnectionFailed(ConnectorError):
    """The database could not be reached or refused the sign-in. No other query can work until that is fixed."""


class WouldLose(ConnectorError):
    """Loading files would replace what a person changed in these tables. It runs only when they agree to lose it."""

    def __init__(self, tables: list[str]):
        super().__init__("WOULD_LOSE", f"You changed {', '.join(tables)} in the SQL Editor. This would replace those changes.")
        self.tables = tables


class NotFound(ConnectorError):
    def __init__(self, what: str = "Data source"):
        super().__init__("NOT_FOUND", f"{what} not found")
