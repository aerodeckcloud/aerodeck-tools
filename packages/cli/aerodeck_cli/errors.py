"""Failures the command can explain without printing a credential."""


class CliError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
