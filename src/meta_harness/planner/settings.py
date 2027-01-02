"""Each console user's own settings, keyed by the signed-in identity the edge names in X-MH-Actor.

The planner keeps them because the New goal form starts from the planner
defaults among them. A user reads and writes only their own row.
"""

from decimal import Decimal
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from meta_harness import db
from meta_harness.work import Work


class PlannerDefaults(BaseModel):
    """What the New goal form starts from."""

    model_config = ConfigDict(extra="forbid")
    repos: list[str] = Field(default_factory=list)
    modality: Literal["fix", "feature", "new-system"] = "fix"
    latitude: float | None = Field(default=None, ge=0, le=1)
    max_usd: Decimal | None = Field(default=None, gt=0)
    auto_merge: bool = False
    # How much a new goal does without asking, as last chosen on New goal or in Settings: ask, standard, full or yolo.
    # It is also the most a connected app may use (edge/connect_tools.py `reaches`). None: not chosen yet, so full when
    # auto_merge is on, else standard.
    autonomy: Literal["ask", "standard", "full", "yolo"] | None = None
    # Whether a new goal starts with adversarial plan review on, as last chosen on New goal.
    plan_review: bool = False
    # What this user's new goal starts with for a tracker, by the tracker's scheme, in place of the sysadmin's
    # default: for Jira, their own project. Every user shares the one Jira site the sysadmin set up.
    tracker_settings: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=10)


class VoiceOverride(BaseModel):
    """How the planner writes to this user. None: the sysadmin's default."""

    model_config = ConfigDict(extra="forbid")
    tone: Literal["casual", "balanced", "formal"] | None = None
    detail: Literal["low", "medium", "high"] | None = None


class BudgetOverride(BaseModel):
    """The spend limit of a task of each size, for this user's goals. None: the sysadmin's default."""

    model_config = ConfigDict(extra="forbid")
    small: Decimal | None = Field(default=None, gt=0)
    medium: Decimal | None = Field(default=None, gt=0)
    large: Decimal | None = Field(default=None, gt=0)


class PlanningOverride(BaseModel):
    """What planning may spend on this user's goals. None: the sysadmin's default."""

    model_config = ConfigDict(extra="forbid")
    max_usd: Decimal | None = Field(default=None, gt=0)
    max_unasked_usd: Decimal | None = Field(default=None, gt=0)


class RepoOverride(BaseModel):
    """This user's own settings for one repo. None: the registry's, or none for a repo it does not list."""

    model_config = ConfigDict(extra="forbid")
    # The commands that check a change in this repo, run for a task that names none.
    default_checks: list[str] | None = Field(default=None, max_length=20)
    # The check on a merge to the base branch that says the change is deployed.
    deploy_check: str | None = Field(default=None, max_length=200)


class Overrides(BaseModel):
    """This user's own values for settings the sysadmin gives a default for (meta_harness/overrides.py)."""

    model_config = ConfigDict(extra="forbid")
    voice: VoiceOverride = Field(default_factory=VoiceOverride)
    budgets: BudgetOverride = Field(default_factory=BudgetOverride)
    planning: PlanningOverride = Field(default_factory=PlanningOverride)
    # The model this user picked for a kind of task, by routing tier: a list of one <engine>:<model>. A tier left out
    # runs Muxxy's choice. It stays a list, which a service from before the menus reads, and only `overrides.picks`
    # reads it: a row saved by the checkboxes before them holds harness pairs, one or several.
    models: dict[str, list[str]] = Field(default_factory=dict)
    # The model this user picked for planning and for reviews, each a list of one as in `models`, which
    # `overrides.job_picks` reads. It is beside `models` and not in it, since a sysadmin may give a tier any name.
    job_models: dict[Literal["planning", "reviews"], list[str]] = Field(default_factory=dict)
    # This user's own checks and deploy check for a repo, by the repo's name in lower case.
    repos: dict[str, RepoOverride] = Field(default_factory=dict)


# Settings this model no longer has. A row saved with one still holds it, and a console page opened before it went still
# sends it.
RETIRED = ("apps_may_merge",)


class UserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planner: PlannerDefaults = Field(default_factory=PlannerDefaults)
    overrides: Overrides = Field(default_factory=Overrides)
    appearance: Literal["light", "dark", "system"] = "system"
    # Browser notifications for new inbox items, once the operator allows them in the browser.
    notifications: bool = False

    @model_validator(mode="before")
    @classmethod
    def _without_retired(cls, data: Any) -> Any:
        """Leaves out a setting this model no longer has, so it stops nobody's settings from being read or saved."""
        return {name: value for name, value in data.items() if name not in RETIRED} if isinstance(data, dict) else data


def read(conn: psycopg.Connection, identity: str) -> UserSettings:
    row = conn.execute("SELECT settings FROM planner.user_settings WHERE identity = %s", (identity,)).fetchone()
    return UserSettings.model_validate(row[0]) if row else UserSettings()


def write(conn: psycopg.Connection, identity: str, settings: UserSettings) -> UserSettings:
    with conn.transaction():
        conn.execute(
            "INSERT INTO planner.user_settings (identity, settings) VALUES (%s, %s) "
            "ON CONFLICT (identity) DO UPDATE SET settings = EXCLUDED.settings, updated_at = now()",
            (identity, Jsonb(settings.model_dump(mode="json"))),
        )
    return settings


MOVES = Work.for_deployment("settings: move people's own picks of a replaced model")
# Where a person's overrides keep their picks of a model: by routing tier, and for planning and reviews.
PICKS = ("models", "job_models")


def move_picks(swaps: dict[str, str]) -> dict[str, dict[str, dict[str, list[str]]]]:
    """Changes every person's own pick of a replaced model to the model that took its place, and returns who changed:
    by person, each pick before and after (`from`, `to`), by its path in their overrides, such as models.easy or
    job_models.planning. A pick is one model alone, saved as <engine>:<model> or as a harness pair, and it keeps its
    form. A longer list is the person's own order, which is left as it is. swaps: each replaced <engine>:<model> with
    the one that took its place. It changes other people's rows, so it runs as the deployment's own work."""
    from meta_harness.config import ai_models

    changed: dict[str, dict[str, dict[str, list[str]]]] = {}
    with db.session(MOVES, autocommit=True) as conn, conn.transaction():
        rows = conn.execute(
            "SELECT identity, settings->'overrides' FROM planner.user_settings "
            "WHERE jsonb_typeof(settings->'overrides') = 'object' FOR UPDATE"
        ).fetchall()
        for identity, mine in rows:
            moved = {}
            for place in PICKS:
                saved = mine.get(place) or {}
                for name, picked in saved.items():
                    if not isinstance(picked, list) or len(picked) != 1:
                        continue
                    profile, model = ai_models.split(picked[0])
                    if model in swaps:
                        new = swaps[model]
                        to = ai_models.pairs({"profile": profile, "models": [new]}) if profile else [new]
                        moved[f"{place}.{name}"] = {"from": picked, "to": to}
                        saved[name] = to
            if moved:
                conn.execute(
                    "UPDATE planner.user_settings SET settings = jsonb_set(settings, '{overrides}', %s), "
                    "updated_at = now() WHERE identity = %s",
                    (Jsonb(mine), identity),
                )
                changed[identity] = moved
    return changed


def saved_overrides(conn: psycopg.Connection, identity: str) -> tuple[Any] | None:
    """The user's overrides as saved, with no default filled in (overrides.of)."""
    return conn.execute(
        "SELECT settings->'overrides' FROM planner.user_settings WHERE identity = %s", (identity,)
    ).fetchone()
