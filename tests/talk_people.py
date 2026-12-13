"""A person's side of a conversation's socket, for a test that runs the code behind the socket itself.

The test client cancels a WebSocket handler when the test leaves it, which the real server does not, so a test
of what happens after a person leaves calls the handler's own function with this stand-in.
"""


class Person:
    """What `inbound.Socket` gives: the person sends these frames, in order, and then is gone."""

    def __init__(self, *sends: str | bytes, path: str = "/v1/me/talk") -> None:
        self._sends, self.got, self.gone, self.closed = list(sends), [], False, False
        self.path = path

    async def receive(self) -> str | bytes | None:
        return self._sends.pop(0) if self._sends else None

    async def send(self, frame: str | bytes) -> None:
        self.got.append(frame)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = True
