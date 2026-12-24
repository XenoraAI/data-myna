from domain.errors import ConnectorError


class FileError(ConnectorError):
    """Something about the file itself. The message is written for the person who picked it."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__("FILE_ERROR", message, hint)
