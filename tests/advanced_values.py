"""Advanced settings a test gives the services, as a sysadmin's save would: a reader asks `advanced.value` on each
use, so a test that sets one here sees it on the next use, with no restart and no database write.

Every other kind of configuration reads as the store has it.
"""

from typing import Any

import pytest

from meta_harness.config import store


def given(monkeypatch: pytest.MonkeyPatch, **values: Any) -> dict[str, Any]:
    """Makes the Advanced document hold these values, on top of what it holds now, and returns it: a test that
    changes the returned dict changes what the next reader gets."""
    real = store.current_document
    document = {**real("advanced"), **values}
    monkeypatch.setattr(store, "current_document", lambda kind: document if kind == "advanced" else real(kind))
    return document
