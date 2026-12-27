"""Agent Chat's two jobs: the architects' turns, and the ADR agent's (chatroom/adr.py). Each call uses the order its
owner confirmed, on that owner's keys, and both jobs spend from the same two limits.

The room serializes turns for an owner. The ledger counts the costs the gateway reports, so a call already
under way can take a balance past zero. A writing check never buys its speaker another call. When it withholds an
automatic reply, another seat tries, within the thread's room (agents.py).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from meta_harness import ai, charter, errors, outbound, owners, prompts, skill_chain, spend, user_keys
from meta_harness.call_provenance import CallProvenance
from meta_harness.chatroom import voices
from meta_harness.config import ai_models, catalog
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import user_keys_api
from meta_harness.run_service import routing, writing
from meta_harness.work import Work

JOB = "chatroom"
# The ADR agent's job. The Costs page shows it apart, and the room's two limits hold it too.
DECISION = "decision"
NO_MODEL = 'Ask a sysadmin to choose a model for "{job}" in Configuration.'
MODEL_CHANGED = "The Agent Chat model list changed. Check the new order before turning agents on again."
ADR_CHANGED = "The ADR agent's model list changed. Check the new order, then ask again."
PURPOSES = (JOB, DECISION, "writing.chatroom")


@dataclass(frozen=True)
class Call:
    """What one call may use. changed: what its owner reads when its model list is not the one they confirmed."""

    # The most tokens one answer may be, with what the model thinks first.
    max_tokens: int
    # The most UTF-8 bytes one whole request may be (ai.ask's max_input_tokens): the instructions, the charter, the
    # writing rules, the skill chain, the answer's schema and the records.
    max_bytes: int
    # How much the model thinks first, as the gateway's own level, which it applies to each provider.
    thinking: str
    seconds: float
    changed: str


# A full proposal is about 500 tokens, and a model that cannot stop thinking spends the rest on that. An architect
# restates a run's records, so none: thinking counts toward the answer's limit, and once used all of it. The largest
# request is a turn on a note with five matching threads, with tools.CONTEXT_BYTES of records, which the tests hold to
# this.
TURN = Call(max_tokens=2048, max_bytes=16384, thinking="off", seconds=ai.SECONDS, changed=MODEL_CHANGED)
# The ADR agent reads the repo's whole rules file, its decisions and the thread, and weighs them before it writes. Its
# answer is about 700 tokens, and the rest is for that. A person waits for it in an open form, so it may take minutes.
WRITE = Call(max_tokens=8192, max_bytes=131072, thinking="medium", seconds=150.0, changed=ADR_CHANGED)
DAY = spend.limit(
    spend.Limit(
        name="chatroom day",
        says="your Agent Chat",
        window_says="today (UTC)",
        raise_it="Try again tomorrow (UTC).",
        purposes=PURPOSES,
        since=spend.day,
        most=lambda: Decimal("1"),
        per_payer=True,
    )
)
MONTH = spend.limit(
    spend.Limit(
        name="chatroom month",
        says="your Agent Chat",
        window_says="this month (UTC)",
        raise_it="Try again next month (UTC).",
        purposes=PURPOSES,
        since=spend.month,
        most=lambda: Decimal("5"),
        per_payer=True,
    )
)


def _valid(models: list[str], kept: catalog.Catalog | None = None) -> bool:
    """Check names and personal keys even before the first catalog arrives."""
    return (
        bool(models)
        and len(set(models)) == len(models)
        and all(
            m.partition(":")[2]
            and routing.provider_of(m.partition(":")[0])
            and (
                kept is None
                or (entry := kept.models.get(m)) is None
                or ("completions" in entry.kinds and entry.selectable)
            )
            for m in models
        )
    )


def _filed(job: str = JOB) -> list[str]:
    """The shipped order, checked even if the file changes while the service is running."""
    try:
        planner = ai_models.planner_file()
        if not isinstance(planner.get("job_fallbacks", {}).get(job, []), list):
            raise ValueError
        filed = ai_models.defaults(job, planner)
        if not _valid(filed):
            raise ValueError
        return filed
    except (AttributeError, KeyError, TypeError, ValueError, FileNotFoundError) as err:
        name = ai_models.BY_KEY[job].name
        raise ai.NoModel(f'Check the models and fallbacks of "{name}" in config/planner.json.') from err


def check_settings() -> None:
    """Check the shipped choice for older deployments and set up personal profiles at service startup."""
    for job in user_keys.OWN_KEYS:
        _filed(job)
    user_keys.backend()
    user_keys.install(user_keys_api.resolve, user_keys_api.job_profile, user_keys_api.providers_of)


def _owner(owner: str) -> str:
    owner = (owner or "").strip().lower()
    if not owner or owners.is_system(owner) or owners.is_service_actor(owner) or owners.asking() not in (None, owner):
        raise errors.NotNow("Sign in to use Agent Chat.")
    return owner


def _models(job: str = JOB) -> list[str]:
    """Only a missing job inherits the file's order. A saved empty list turns the job off."""
    chosen = ai_models.call_models(job)
    if chosen is None:
        chosen = _filed(job)
    if not _valid(chosen, catalog.current()):
        raise ai.NoModel(NO_MODEL.format(job=ai_models.BY_KEY[job].name))
    return chosen


def _confirmation(models: list[str]) -> str:
    """Keep existing one-model consent. Every fallback and its position must appear in a new confirmation."""
    return models[0].partition(":")[2] if len(models) == 1 else ", ".join(models)


def _usable(owner: str, models: list[str]) -> list[str]:
    """Skip providers without a personal key. A cached standing alone cannot prove a key is still there."""
    if not user_keys.enabled():
        raise user_keys.NoKeys("Agent Chat needs personal model keys. Ask a sysadmin to enable them.")
    usable = ai_models.for_providers(models, list(user_keys_api.held(owner)))
    if usable and user_keys_api.standing(owner) == user_keys_api.PROFILE:
        return usable
    providers = dict.fromkeys(routing.provider_of(m.partition(":")[0]) for m in models)
    names = " or ".join(user_keys.NAMES[p] for p in providers if p)
    raise user_keys.NoKeys(f"Add a key for {names} in Settings to use agents.")


def status(owner: str, job: str = JOB) -> dict:
    """The job's models and the owner's UTC balances. A settings or key problem leaves the notebook usable."""
    owner = _owner(owner)
    now = datetime.now(UTC)
    result: dict = {"model": "", "problem": None, "invalid": False}
    with Work.as_user(owner).run() as work:
        try:
            models = _models(job)
            result["model"] = _confirmation(models)
            _usable(owner, models)
            if not ai.gateway_configured():
                raise ai.NoModel("Ask a sysadmin to set up model calls for Agent Chat.")
        except (ai.NoModel, user_keys.NoKeys) as err:
            result["invalid"] = True
            result["problem"] = str(err)
        except Exception:  # noqa: BLE001 - never report a key store's details to the room
            result["problem"] = "Muxxy couldn't check your Agent Chat settings. Try again."
        for period, rule, reset in (
            ("day", DAY, spend.day(now) + timedelta(days=1)),
            ("month", MONTH, spend.month(spend.month(now) + timedelta(days=31))),
        ):
            limit = rule.most()
            assert limit is not None
            try:
                left = max(Decimal(0), limit - rule.total(work, now))
            except Exception:  # noqa: BLE001 - no available balance until the ledger can be read
                left = Decimal(0)
                result["problem"] = result["problem"] or "Muxxy couldn't check your Agent Chat budget. Try again."
            result[period] = {"limit_usd": float(limit), "remaining_usd": float(left), "resets_at": reset.isoformat()}
    return result


def over(owner: str) -> str | None:
    """What an owner reads when a limit would refuse their next call, for a form that says so before they ask."""
    owner = _owner(owner)
    reached = spend.over(Work.as_user(owner).paid_by(owner), JOB)
    return str(reached) if reached else None


def chain() -> list[skill_chain.Link]:
    """The skills each architect's answer runs, in order: the voice of the seat that speaks, then the plain-language
    skill, told that the room's owner reads it and the tone the work in effect asks for."""
    reader = prompts.render("chatroom-reader", tone=writing.tone())
    return [skill_chain.OneOf(voices.VOICES), skill_chain.Step(writing.filed()["plain_skill"], told=reader)]


async def ask(
    owner: str,
    role: str,
    repo: str,
    confirmed_model: str,
    prompt: str,
    schema: dict,
    *,
    goal_id: str = "",
    task_id: str = "",
) -> tuple[dict, CallProvenance]:
    """Ask once for a name or a turn, and return the answer with the call that made it. A turn's answer runs the skill
    chain. A name is no writing, so it runs none. The caller supplies the room's checked records and response schema.
    goal_id, task_id: what the turn is about, when it is one run's report.

    The answer comes back unchecked. voices.pick or Invitation.read holds the rules for it and says what broke.
    """
    naming = "names" in schema.get("properties", {})
    return await call(
        JOB,
        TURN,
        owner,
        role,
        repo,
        confirmed_model,
        prompts.render("chatroom-name") if naming else prompts.render("chatroom-turn-v2"),
        prompts.render("chatroom-input", records=prompt),
        schema,
        chain=None if naming else chain,
        goal_id=goal_id,
        task_id=task_id,
    )


async def call(
    job: str,
    kind: Call,
    owner: str,
    role: str,
    repo: str,
    confirmed_model: str,
    system: prompts.Prompt,
    records: prompts.Prompt,
    schema: dict,
    *,
    chain: Callable[[], Sequence[skill_chain.Link]] | None = None,
    goal_id: str = "",
    task_id: str = "",
) -> tuple[dict, CallProvenance]:
    """One paid call for a room's owner, on the models they confirmed. chain: gives the skills the answer runs, asked as
    the owner, whose tone they take. The answer comes back unchecked, with the call that made it.

    Raises:
        errors.NotNow: The model list is not the one the owner confirmed.
        user_keys.NoKeys: The owner has no key for any of the models.
        spend.OverLimit: A limit is reached.
        ai.AiError: The model could not answer. It says nothing of the request, which is private.
    """
    owner = _owner(owner)
    with Work.as_user(owner, role).paid_by(owner).about(repo).on(goal_id, task_id).run() as work:
        models = _models(job)
        if _confirmation(models) != confirmed_model:
            raise errors.NotNow(kind.changed)
        usable = _usable(owner, models)
        try:
            with user_keys.confirmed_chat_models(usable):
                answer = await skill_chain.ask(
                    work,
                    job,
                    usable[0],
                    writing_rules.after(charter.after(system)),
                    records,
                    schema,
                    chain=chain() if chain else (),
                    max_input_tokens=kind.max_bytes,
                    max_tokens=kind.max_tokens,
                    timeout=kind.seconds,
                    extra={"thinking": kind.thinking},
                )
        except ai.AiError as err:
            # The gateway can repeat part of a private prompt in its refusal.
            if not err.sent:
                raise
            # Why the model stopped is one word of the gateway's, such as "length". Anything else could be private.
            finish = err.finish if err.finish.isidentifier() else ""
            raise ai.AiError("The Agent Chat model couldn't answer.", finish=finish, status=err.status) from None
        return answer.data, answer.call


async def prepare(text: str) -> outbound.Checked:
    """A speaker's words, redacted. Their style is the skill chain's, which wrote them (`chain`), so nothing checks it."""
    return await outbound.prepare(
        text,
        outbound.Context(
            outbound.OWN, outbound.COMMENT, outbound.GENERATED, redact=True, reader=outbound.ENGINEER, private=True
        ),
    )
