"""Whether what a person said is a yes to a question of Muxxy's (docs/technical-design.md, "Talk with Muxxy").

A command that asks first runs on the person's own yes. The model says when they gave one, and it can take a
"no", a cough or a question for a yes. So the planner reads their words too, and nothing but a clear yes runs
the command. Any word of a no makes the answer a no. Words that hold back or ask something are no clear answer,
and neither is a yes among them.
"""

from __future__ import annotations

import enum
import re

# The words and phrases of a yes, those of a no, and those that hold back, put it off or ask something.
YES = frozenset("yes yeah yep yup yea sure ok okay correct confirm confirmed absolutely definitely".split())
GO = ("go ahead", "go for it", "do it", "please do", "sounds good", "that's right", "of course")
NO = frozenset("no nope nah not don't dont never stop".split())
HOLDS = frozenset("but wait instead unless forget leave later what why how which".split())


class Answer(enum.Enum):
    YES = enum.auto()
    NO = enum.auto()
    UNCLEAR = enum.auto()


def answer(said: str) -> Answer:
    """What the person's words answer. No words, as a noise leaves, are no clear answer."""
    words = re.findall(r"[a-z']+", said.casefold().replace("’", "'"))
    if NO.intersection(words):
        return Answer.NO
    if "?" in said or HOLDS.intersection(words):
        return Answer.UNCLEAR
    spoken = f" {' '.join(words)} "
    if YES.intersection(words) or any(f" {phrase} " in spoken for phrase in GO):
        return Answer.YES
    return Answer.UNCLEAR
