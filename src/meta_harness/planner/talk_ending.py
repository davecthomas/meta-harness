"""How a spoken conversation ends with no press (docs/technical-design.md, "Talk with Muxxy"): the person asks Muxxy
to stop listening, or Muxxy hears nothing it can use for a while.

For the first, the model calls `stop_listening`. For the second, `Listening` keeps the time since Muxxy last helped the
person. Something heard is useful once a tool call answers it, and words typed or pressed always are. So voices in the
room keep no conversation open: Muxxy may reply to them, but it has nothing to look up or do.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

# The tool the model calls when the person asks it to stop listening.
STOP = "stop_listening"
STOP_SCHEMA: dict[str, Any] = {
    "name": STOP,
    "description": (
        "Ends the conversation and turns the person's microphone off. Call it when the person tells you to stop "
        "listening, in any words, such as `that's all` or `goodbye`. Say nothing before it or after it."
    ),
    "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
}
# The frame that tells the console the conversation is ending, so it turns the microphone off at once. The `ended`
# frame follows, once the gateway has said what the conversation cost.
ENDING = "ending"
# How long Muxxy listens after its last useful reply has played.
SECONDS = 45.0
# How long the person has to speak after any other reply, such as one that asks them to say it again.
REPLY_SECONDS = 10.0
# The most that speech, a reply under way and the time after a reply add to SECONDS.
MORE_SECONDS = 30.0
# The longest wait between two looks at the time left.
LOOK_SECONDS = 1.0
# How long a tool call still under way has to finish once the person asks Muxxy to stop listening.
FINISH_SECONDS = 10.0
# What the person reads when Muxxy heard nothing it could use.
NOTHING_HEARD = (
    "Muxxy heard nothing it could help with for a while, so it stopped listening. Press Talk with Muxxy to start again."
)


@dataclass
class Listening:
    """How long Muxxy has listened with nothing useful heard."""

    clock: Callable[[], float] = time.monotonic
    # When Muxxy last helped the person: the end of its useful reply, which may still be playing.
    since: float = field(init=False)
    # Samples of Muxxy's voice a second, and when the last of the voice sent so far will have played.
    rate: float = 0.0
    playing: float = 0.0
    # Whether the voice that comes now answers something useful.
    useful: bool = False
    # Whether the person is speaking, and how many tool calls are under way.
    speaking: bool = False
    calls: int = 0

    def __post_init__(self) -> None:
        self.since = self.clock()

    def opened(self, rate: Any) -> None:
        """The model's side opened. rate: the samples a second of Muxxy's voice, as the gateway gave it."""
        self.rate = float(rate) if isinstance(rate, int | float) else 0.0
        self.since, self.speaking = self.clock(), False

    def spoke(self, typed: bool) -> None:
        """The person said something. typed: they typed it or pressed it, so it was meant for Muxxy."""
        self.speaking, self.useful = False, False
        if typed:
            self.helped()

    def helped(self) -> None:
        """What the person said was useful. The time starts again, at the end of what Muxxy says next."""
        self.useful = True
        self.since = max(self.since, self.clock(), self.playing)

    @contextlib.contextmanager
    def working(self) -> Iterator[None]:
        """Holds the time while a tool call is under way."""
        self.calls += 1
        try:
            yield
        finally:
            self.calls -= 1

    def plays(self, sound: bytes) -> None:
        """A piece of Muxxy's voice was sent: 16-bit mono sound, which plays after the piece before it."""
        if self.rate <= 0:
            return
        self.playing = max(self.playing, self.clock()) + len(sound) / 2 / self.rate
        if self.useful:
            self.since = max(self.since, self.playing)

    def cut_off(self) -> None:
        """The person spoke over Muxxy, whose voice stopped."""
        now = self.clock()
        self.playing, self.since = min(self.playing, now), min(self.since, now)

    def left(self, replying: bool) -> float:
        """The seconds until Muxxy stops listening, 0 or less once it should. replying: a reply is under way or still
        to come. Nobody is cut off as they speak or are spoken to, for as long as MORE_SECONDS allows."""
        if self.calls:
            return SECONDS
        ends, last = self.since + SECONDS, self.since + SECONDS + MORE_SECONDS
        if self.speaking or replying:
            ends = last
        elif self.playing > self.since:
            ends = min(max(ends, self.playing + REPLY_SECONDS), last)
        return ends - self.clock()
