"""The frames of a conversation with Muxxy that more than one service sends the console.

The planner holds a conversation (planner/talk.py) and the edge passes it on (edge/talk.py). Either may end it,
and the console draws one ending whoever did: the `ended` frame, which says why in a word, says it again in a
sentence that tells the person what to do, and says what the conversation cost.
"""

from __future__ import annotations

import json

# Why a conversation ended, as the `ended` frame names it. YOU: the person ended it. TIME, QUIET: the gateway's
# limits. LIMIT: a spend limit. OFF: it never opened (no model, no key, no sign-in). FAILED: it opened and broke.
YOU, TIME, QUIET, LIMIT, OFF, FAILED = "you", "time", "quiet", "limit", "off", "failed"
# The first frame the console sends on the edge's own address: the ticket that says who is talking.
TICKET = "ticket"


def ended(reason: str, says: str, usd: str = "0") -> str:
    """The last frame of a conversation, as text: why it ended, the sentence the person reads, and its cost."""
    return json.dumps({"type": "ended", "reason": reason, "says": says, "usd": usd})
