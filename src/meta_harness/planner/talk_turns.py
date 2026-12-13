"""Whether a turn of the model's that ended was its answer to what the person last said
(docs/technical-design.md, "Talk with Muxxy").

The gateway ends a turn (`turn_end`) for each reply of the model's, and a reply may come too early to be that
answer. The person may say "yes" while Muxxy is still asking, so the next turn to end is the question's own. A
reply that calls a tool ends its turn before the call's result is in, and the answer is the reply after it. The
planner ends a question nobody said yes to, and writes the line for a reply with no tool call, only at a turn
that was the answer.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Turns:
    """The model's side of one opening of a conversation, as its frames pass."""

    # Whether a reply is under way or still to come.
    due: bool = False
    # Whether that reply began before the person last spoke, so it answers something earlier.
    earlier: bool = False
    # Whether that reply called a tool.
    called: bool = False

    def asked(self) -> None:
        """The planner sent the model something it replies to, as it does to open the conversation."""
        self.due = True

    def speaking(self) -> None:
        """The person began to speak: a reply under way answers something earlier."""
        self.earlier = self.earlier or self.due

    def spoke(self) -> None:
        """The person said something, aloud or typed, which the model now replies to."""
        self.speaking()
        self.due = True

    def call(self) -> None:
        """The reply under way called a tool."""
        self.called = True

    def ended(self) -> bool:
        """A turn ended. Returns whether it was the model's whole answer to what the person last said."""
        answered = not self.called and not self.earlier
        # After a call the reply to its result is still to come, and it answers what the call was for.
        self.due, self.earlier, self.called = self.called, self.called and self.earlier, False
        return answered
