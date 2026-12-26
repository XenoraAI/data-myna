from domain.errors import ConnectorError


class FileError(ConnectorError):
    """Something about the file itself. The message is written for the person who picked it."""

    def __init__(self, message: str, hint: str | None = None, code: str = "FILE_ERROR"):
        super().__init__(code, message, hint)
