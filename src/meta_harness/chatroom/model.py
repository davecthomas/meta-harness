"""The Chatroom job. Each turn asks the model its owner confirmed, on that owner's keys.

The room serializes turns for an owner. The ledger counts the costs the gateway reports, so a call already
under way can take a balance past zero. A writing check never buys another call.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from jsonschema import Draft202012Validator

from meta_harness import ai, charter, errors, outbound, owners, prompts, spend, user_keys
from meta_harness.chatroom import voices
from meta_harness.config import ai_models
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import user_keys_api
from meta_harness.run_service import routing
from meta_harness.work import Work

JOB = "chatroom"
NO_MODEL = "Ask a sysadmin to choose a model for Agent Chat in Configuration."
MODEL_CHANGED = "The Agent Chat model changed. Check the new model before turning agents on again."
PURPOSES = (JOB, "writing.chatroom")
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


def _filed() -> dict:
    """The shipped choice, checked even if the file changes while the service is running."""
    try:
        filed = ai_models.planner_file()[JOB]
        if f"{filed['engine']}:{filed['model']}" not in ai_models.known_for(ai_models.BY_KEY[JOB]):
            raise ValueError
        return filed
    except (KeyError, TypeError, ValueError, FileNotFoundError) as err:
        raise ai.NoModel("Choose a listed model for chatroom in config/planner.json.") from err


def check_settings() -> None:
    """Check the shipped choice for older deployments and set up personal profiles at service startup."""
    _filed()
    user_keys.backend()
    user_keys.install(user_keys_api.resolve, user_keys_api.job_profile, user_keys_api.providers_of)


def _owner(owner: str) -> str:
    owner = (owner or "").strip().lower()
    if not owner or owners.is_system(owner) or owners.is_service_actor(owner) or owners.asking() not in (None, owner):
        raise errors.NotNow("Sign in to use Agent Chat.")
    return owner


def _model() -> tuple[str, str]:
    """Read the current choice on each turn. Only a missing job inherits the file's model."""
    filed = _filed()
    chosen = ai_models.with_model(JOB, filed)
    engine, name = chosen["engine"], chosen["model"]
    if chosen != filed and f"{engine}:{name}" not in ai_models.known_for(ai_models.BY_KEY[JOB]):
        raise ai.NoModel(NO_MODEL)
    return engine, name


def _key(owner: str, engine: str) -> None:
    """A cached standing alone cannot tell whether the owner just removed this provider's key."""
    if not user_keys.enabled():
        raise user_keys.NoKeys("Agent Chat needs personal model keys. Ask a sysadmin to enable them.")
    provider = routing.provider_of(engine)
    if not provider:
        raise ai.NoModel(NO_MODEL)
    if user_keys_api.standing(owner) != user_keys_api.PROFILE or provider not in user_keys_api.held(owner):
        raise user_keys.NoKeys(f"Add a key for {user_keys.NAMES[provider]} in Settings to use agents.")


def status(owner: str) -> dict:
    """The owner's model and UTC balances. A settings or key problem leaves the notebook usable."""
    owner = _owner(owner)
    now = datetime.now(UTC)
    result: dict = {"model": "", "problem": None, "invalid": False}
    with Work.as_user(owner).run() as work:
        try:
            engine, result["model"] = _model()
            _key(owner, engine)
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


async def ask(owner: str, role: str, repo: str, confirmed_model: str, prompt: str, schema: dict) -> dict:
    """Ask once for a name or a turn. The caller supplies the room's checked records and response schema."""
    owner = _owner(owner)
    with Work.as_user(owner, role).paid_by(owner).about(repo).run() as work:
        engine, name = _model()
        if name != confirmed_model:
            raise errors.NotNow(MODEL_CHANGED)
        _key(owner, engine)
        if "names" in schema.get("properties", {}):
            system = prompts.render("chatroom-name")
        else:
            architects = "\n".join(f"{voice}: {voices.instructions(voice)}" for voice in voices.VOICES)
            system = prompts.render("chatroom-turn", architects=architects)
        records = prompts.render("chatroom-input", records=prompt)
        try:
            answer = await ai.ask(
                work,
                JOB,
                f"{engine}:{name}",
                writing_rules.after(charter.after(system)),
                records,
                schema,
                purpose=JOB,
                max_input_tokens=8192,
                max_tokens=256,
            )
        except ai.AiError as err:
            # The gateway can repeat part of a private prompt in its refusal.
            if not err.sent:
                raise
            raise ai.AiError("The Agent Chat model couldn't answer.", status=err.status) from None
        if not Draft202012Validator(schema).is_valid(answer.data):
            raise ai.AiError("The Agent Chat model gave an invalid answer.")
        return answer.data


async def prepare(text: str) -> outbound.Checked:
    """Redact a speaker's words and withhold them if the local writing check fails."""
    return await outbound.prepare(
        text,
        outbound.Context(
            outbound.OWN, outbound.COMMENT, outbound.GENERATED, redact=True, reader=outbound.ENGINEER, scan_only=True
        ),
    )
