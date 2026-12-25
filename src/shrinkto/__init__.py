"""shrinkto: make a file fit under a size limit with one command."""

__version__ = "0.1.0"


class ShrinkError(Exception):
    """A problem we can explain to the user in plain English."""

    def __init__(self, message: str, tip: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.tip = tip
