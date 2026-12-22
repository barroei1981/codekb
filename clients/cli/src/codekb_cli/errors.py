EXIT_USAGE = 1
EXIT_AUTHENTICATION = 2
EXIT_SERVER = 3


class CliError(Exception):
    """A failure the command line reports and exits on; ``code`` is the process exit code."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
