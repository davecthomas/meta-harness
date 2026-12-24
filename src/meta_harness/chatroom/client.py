"""The worker's one-way handoff. Neither call reads a conversation."""

from dataclasses import asdict, dataclass

from meta_harness import environment, fallback, remote, retrying


@dataclass(frozen=True)
class Offer:
    """Permission for this start alone. Another start can have the same run ID."""

    task_id: str
    run_id: str
    start_event_id: str
    generation: int


class ChatroomClient:
    """Chatroom checks the start and consent. The sandbox supplies only the text."""

    def __init__(self, api_key: str) -> None:
        self._auth = remote.bearer(api_key)

    def _connect(self) -> remote.Remote:
        # Neither a repeated offer nor a repeated note can replace the first one for its start.
        return remote.connect(
            "chatroom", fallback.address(environment.MH_CHATROOM_URL), self._auth, repeat=retrying.always
        )

    async def offer(self, task_id: str, run_id: str, repo: str) -> Offer | None:
        """Ask about a live start. An absent or unrecognized answer leaves the tool unchanged."""
        async with self._connect() as service:
            answer = await service.post("/v1/chatroom/offer", json={"task_id": task_id, "run_id": run_id, "repo": repo})
        if not isinstance(answer, dict) or answer.keys() != {"start_event_id", "generation"}:
            return None
        start, generation = answer["start_event_id"], answer["generation"]
        # Only offer a field if both values fit the note endpoint's request.
        if not isinstance(start, str) or not start.strip() or len(start) > 300:
            return None
        if type(generation) is not int or not 0 <= generation < 2**63:
            return None
        return Offer(task_id, run_id, start, generation)

    async def note(self, offer: Offer, text: str) -> None:
        """Send one note with the original offer, even if a newer start now has this run ID."""
        async with self._connect() as service:
            await service.post("/v1/chatroom/notes", json={**asdict(offer), "text": text})
