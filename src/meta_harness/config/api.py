"""The configuration part of the REST API.

    GET  /v1/config                       every kind: its title, description and active version; max_sandboxes;
                                          servers, how many servers run them;
                                          spend_ceilings, each task policy ceiling's default and highest amount;
                                          advanced, each Advanced setting's default and range, by key;
                                          as_deployment, what a harness profile or a repo that leaves its own
                                          setting out gets: Database beside every run, and each repo's File
                                          headers and theme labels; autoscale, whether Muxxy adds and removes
                                          servers by itself, so max_sandboxes is the most at once
    GET  /v1/display                      how numbers, money, dates and times read: the locale and the time zone
                                          the services write in, defaults included, for every signed-in person
    GET  /v1/config/catalog               the latest complete list of models Muxxy can use
    GET  /v1/config/ai-models             the AI models page's state for the saved version (ai_models.state): every
                                          job, tier and the classifiers with its models and what may go there, what
                                          would stop a save, the warnings with their fixes, and what can be replaced
    POST /v1/config/ai-models/draft       the same state for a draft: {document}; it saves nothing
    POST /v1/config/ai-models/replace     replace models in every job, tier and classifier, as one new version:
                                          {replacements}; with review, a swap that would add a warning saves nothing
                                          and answers the swapped draft
    POST /v1/config/ai-models/preview     for a page opened before the deploy: what can take a model's place in a draft
    GET  /v1/config/models                the installed library's prices for Other harnesses
    GET  /v1/config/classifiers           the router classifier's engines, each with its models, for the tier form
    GET  /v1/config/images                the harness images the deployment builds, for a profile's image; 422
                                          says why when they cannot be listed
    GET  /v1/config/images/programs       the programs a harness image has, ?image= (empty: the default), for a
                                          profile's bash allowlist; 422 says why when they cannot be listed
    GET  /v1/config/tools                 the tools a harness profile may name, for a profile's tools
    GET  /v1/config/{kind}                the active version, with its document
    GET  /v1/config/{kind}/versions       the version history, newest first
    PUT  /v1/config/{kind}                save a new version: {document, note}; 422 lists every reason it is refused
    POST /v1/config/{kind}/rollback       make an earlier version active again: {version, note}
    POST /v1/config/skills/read           read a skill from a git repository or from uploaded files, to look at
                                          before it is saved: nothing is saved here
    GET  /v1/config/skills/source         what a git repository offers an import, ?url=&ref=: its branches and
                                          tags, and the directories that hold a SKILL.md at ref; 422 says why
                                          when it cannot be read

The planner process serves it for every kind, until the run service has an
HTTP API of its own. Every save and rollback is a `config_changed` event with
the operator as actor, and runs the owning service's on_change.
"""

from meta_harness import errors
from typing import Any, Callable

from fastapi import APIRouter, Depends, Query
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from meta_harness import owners, spoken
from meta_harness.config import advanced, ai_models, catalog, images, programs, replacements, skills, store
from meta_harness.config.classifiers import classifier_engines
from meta_harness.config.kinds import (
    GOAL_SPEND_CEILING_USD,
    KINDS,
    KNOWN_TOOLS,
    MAX_GOAL_USD,
    MAX_TASK_USD,
    ConfigError,
    default_task_ceiling,
    most_sandboxes,
    servers_there_are,
)
from meta_harness.config.models import catalog as comparison_models, embedding_catalog
from meta_harness.planner import repos
from meta_harness import inbound


class SaveIn(BaseModel):
    document: dict[str, Any]
    note: str | None = Field(default=None, max_length=500)


class ReplaceIn(BaseModel):
    """The models to replace, each <engine>:<model> with the one that takes its place: a row's `swap`, or
    `replace_all`, from the page's state."""

    replacements: dict[str, str | None] = Field(min_length=1)
    # True from the page that opens its review with a warning: a swap that would add one then saves nothing. A page
    # opened before the deploy cannot show a warning and sends none, and its swap saves as a save of its own would.
    review: bool = False


class DraftIn(BaseModel):
    """A draft of the AI models, as the page holds it: a tier may name its `profile` once and its models alone."""

    document: dict[str, Any]
    # Swaps to apply to the draft first: a row's `swap`, for a page that holds other unsaved changes.
    replacements: dict[str, str] = Field(default_factory=dict)


class PreviewIn(BaseModel):
    document: replacements.Draft
    model: str = Field(min_length=1)
    replacement: str | None = Field(default=None, min_length=1)


class SkillIn(BaseModel):
    """Where to read a skill from: a git repository (url, with a branch or tag and a path inside it), or its
    files, uploaded."""

    url: str | None = Field(default=None, max_length=500)
    ref: str | None = Field(default=None, max_length=200)
    path: str | None = Field(default=None, max_length=500)
    files: dict[str, str] | None = None


class RollbackIn(BaseModel):
    version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=500)


def spend_ceilings() -> dict[str, dict[str, str]]:
    """Each spend ceiling the task policy sets, by its key: what it is when the policy leaves it out, and the
    highest amount a save takes (kinds.check_task_policy). The console's fields show these rather than copy them."""
    return {
        "max_goal_usd": {"default": f"{GOAL_SPEND_CEILING_USD:.2f}", "most": f"{MAX_GOAL_USD:.2f}"},
        "max_task_usd": {"default": f"{default_task_ceiling():.2f}", "most": f"{MAX_TASK_USD:.2f}"},
    }


def router(
    pool: Callable[[], ConnectionPool],
    operator: Callable[..., str],
    events: Any,
    extra_check: Callable[[str, dict[str, Any]], list[str]] | None = None,
    on_change: Callable[[str, dict[str, Any]], None] | None = None,
    key_sets: Callable[[], dict[frozenset[str], int]] | None = None,
    on_replaced: Callable[[dict[str, str], dict[str, Any], str], None] | None = None,
) -> APIRouter:
    """The configuration API. extra_check adds the owning service's own reasons to refuse a document, such as
    the planner's: a repo an open goal names cannot leave the registry. on_change is what the owning service does
    once a version is active, with its kind and document, such as the planner's: a setting the save fixed leaves
    what needs the operator at once. key_sets says how many people hold exactly each set of providers' keys, which
    the AI models' warnings are about (the planner's user_keys_api.key_sets). on_replaced is what the owning service
    does once a model replacement is saved, with each replaced model and the one that took its place, the saved
    version, and who replaced them: the planner moves people's own picks and tells those whose goals ran on one."""
    api = APIRouter()

    def refuse_extra(kind: str, document: dict[str, Any]) -> None:
        reasons = extra_check(kind, document) if extra_check else []
        if reasons:
            raise inbound.Refused(reasons)

    def kind_or_404(kind: str) -> str:
        if kind not in KINDS:
            raise errors.NotThere(
                f"no configuration kind `{kind}`; the kinds are {', '.join(f'`{name}`' for name in KINDS)}"
            )
        return kind

    def changed(kind: str, saved: dict[str, Any], who: str) -> None:
        store.announce(events, saved, who)
        if on_change:
            on_change(kind, saved["document"])

    def models_state(document: dict[str, Any], current: catalog.Catalog | None) -> dict[str, Any]:
        """The AI models page's state for a version, saved or draft, checked as a save of it now would be. Its
        warnings count the keys other people hold, so only someone who may change the AI models gets them: a reader
        gets the same state with no warnings, and the page draws for them too."""
        others = {name: store.active_document(name)[1] for name in KINDS if name != "ai_models"}
        before = ai_models.Snapshot(store.active_document("ai_models")[1], current)
        holders = key_sets() if key_sets and owners.changes_area("ai_models") else {}
        return ai_models.state(document, others, current, holders, before)

    # Who reads and changes each kind is the access table's (access_levels.py): every service's app holds each route
    # to it by its path (auth.held_to_table). Every user reads most kinds and only a sysadmin changes one. This list
    # holds the kinds the asker reads.
    @api.get(
        "/v1/config",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the configuration kinds with their versions, who edited them and the limits now in force.",
                (
                    "what can I configure",
                    "list the configuration",
                    "show the settings",
                    "which configuration kinds are there",
                ),
            )
        ),
    )
    def kinds(who: str = Depends(operator)) -> dict:
        with pool().connection() as conn:
            items = []
            for name, kind in KINDS.items():
                if not owners.reads_area(name):
                    continue
                current = store.active(conn, name)
                items.append(
                    {
                        "kind": name,
                        "title": kind.title,
                        "description": kind.description,
                        "version": current["version"],
                        "edited_by": current["edited_by"],
                        "created_at": current["created_at"],
                    }
                )
            # What the Advanced tab shows beside each field: the default a save of the active documents leaves
            # in force, and the range their check holds a value to.
            tuned = store.active(conn, advanced.KIND)["document"]
            settings = advanced.served(tuned, {kind: store.active(conn, kind)["document"] for kind in advanced.READS})
            scales = bool(advanced.resolved(advanced.SETTINGS["autoscale"], tuned, {})[0])
            # What a profile or a repo whose entry leaves its own setting out gets: "as the deployment".
            listed = (store.active(conn, "repos")["document"].get("repos") or {}).keys()
            deployment = {
                "sandbox_services": bool(advanced.resolved(advanced.SETTINGS["sandbox_services"], tuned, {})[0]),
                "repos": repos.as_deployment(tuned, listed),
            }
        try:
            ceiling = most_sandboxes()
        except ConfigError:
            ceiling = None
        return {
            "kinds": items,
            "source": "db" if store.from_database() else "file",
            "max_sandboxes": ceiling,
            "servers": servers_there_are(),
            "spend_ceilings": spend_ceilings(),
            "advanced": settings,
            "as_deployment": deployment,
            "autoscale": scales,
        }

    @api.get(
        "/v1/display",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says the locale and time zone Muxxy uses to write numbers, money and dates.",
                ("what locale is set", "which time zone does Muxxy use", "show the display settings"),
            )
        ),
    )
    def display_settings(who: str = Depends(operator)) -> dict:
        """The Advanced settings locale and time_zone as the services read them now, defaults included
        (display.py), for every signed-in person: the console writes numbers and money in the same locale, and
        dates and times in the viewer's own time zone."""
        return {"locale": advanced.value("locale"), "time_zone": advanced.value("time_zone")}

    @api.get(
        "/v1/config/catalog",
        openapi_extra=spoken.route(
            spoken.Unspoken("It fills the model pickers with every priced model.", never=spoken.Never.FORM)
        ),
    )
    def model_catalog(who: str = Depends(operator)) -> dict:
        return catalog.served()

    @api.get(
        "/v1/config/models",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the priced models Muxxy can compare for other harnesses.",
                ("which models can be compared", "list the comparison models", "what models can I compare"),
            )
        ),
    )
    def models(who: str = Depends(operator)) -> dict:
        """Prices the installed library can compare for Other harnesses."""
        return {"models": comparison_models()}

    @api.get(
        "/v1/config/embedding-models",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the priced embedding models that compare a new goal with open ones.",
                ("which embedding models are there", "list the embedding models", "what embedding models can I use"),
            )
        ),
    )
    def embedding_models(who: str = Depends(operator)) -> dict:
        """Every priced embedding model, as <engine>:<model>: what compares a new goal with the open ones."""
        return {"models": embedding_catalog()}

    @api.get(
        "/v1/config/images",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the harness images the deployment builds and which one is the default.",
                ("which harness images are there", "list the harness images", "what is the default image"),
            )
        ),
    )
    def harness_images(who: str = Depends(operator)) -> dict:
        """The harness images the deployment builds (meta_harness.config.images), and the default's name."""
        try:
            return {"images": images.built(), "default": images.DEFAULT_IMAGE}
        except images.ImagesUnreadable as err:
            raise errors.YoursToFix(str(err)) from err

    @api.get(
        "/v1/config/images/programs",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the programs a harness image has, for a profile's bash allowlist.",
                ("which programs does the image have", "list the image programs", "what can the harness image run"),
                takes={"image": spoken.Input.words()},
            )
        ),
    )
    def image_programs(image: str | None = Query(default=None, max_length=300), who: str = Depends(operator)) -> dict:
        """The programs a harness image has (meta_harness.config.programs), for a profile's bash allowlist."""
        try:
            return programs.listed(image)
        except programs.ProgramsUnreadable as err:
            raise errors.YoursToFix(str(err)) from err

    @api.get(
        "/v1/config/tools",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the tools a harness profile may name.",
                ("which tools can a profile use", "list the profile tools", "what tools are allowed"),
            )
        ),
    )
    def profile_tools(who: str = Depends(operator)) -> dict:
        """The tools a harness profile may name: the ones the save takes (kinds.KNOWN_TOOLS)."""
        return {"tools": sorted(KNOWN_TOOLS)}

    @api.get(
        "/v1/config/ai-models",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists every model Muxxy uses by job and the ones due for replacement.",
                ("which models does Muxxy use", "list the models by job", "which models need replacing"),
            )
        ),
    )
    def every_model(who: str = Depends(operator)) -> dict:
        """Every model Muxxy uses, by job, as the services read them now, and the page's state for the saved version
        (ai_models.state). A reader who may not change the AI models gets the state with no warnings, which count
        the keys other people hold. The fields beside it are the ones a page opened before the deploy reads, and a
        later pull request removes them."""
        version, document = store.active_document("ai_models")
        current = catalog.current()
        return {
            **ai_models.page(current),
            "to_replace": replacements.to_replace(document, current),
            "version": version,
            "state": models_state(document, current),
        }

    @api.post(
        "/v1/config/ai-models/draft",
        openapi_extra=spoken.route(spoken.Unspoken("It checks the unsaved draft the AI models page holds.")),
    )
    def draft_models(body: DraftIn, who: str = Depends(operator)) -> dict:
        """The page's state for a draft, in the form a save would store it. It saves nothing: opening the review
        checks the draft here, so problems show before Save."""
        current = catalog.current()
        document = ai_models.normalized(body.document)
        if body.replacements:
            document = replacements.swapped(document, body.replacements)
        return {"document": document, "state": models_state(document, current)}

    # It stays for a page opened before the deploy, and a later pull request removes it: the page now sends its
    # draft to the draft route.
    @api.post(
        "/v1/config/ai-models/preview",
        openapi_extra=spoken.route(spoken.Unspoken("The model picker needs the unsaved draft on the page.")),
    )
    def preview_model(body: PreviewIn, who: str = Depends(operator)) -> dict:
        return replacements.preview(body.document, body.model, body.replacement, catalog.current())

    @api.post(
        "/v1/config/ai-models/replace",
        openapi_extra=spoken.route(
            spoken.Unspoken("A sysadmin must review prices and affected jobs before replacing models.")
        ),
    )
    def replace_models(body: ReplaceIn, who: str = Depends(operator)) -> dict:
        """Replace the chosen models in every job, tier and classifier, as one new version, checking each choice
        again under the active version's lock. The answer is the saved version with `saved` true and the page's
        `state`. With `review`, a swap that would add a warning, such as leaving someone without reviews, saves
        nothing: the answer is `saved` false with the swapped draft as `document` and its `state`, for the page's
        review. The body without `review` stays for a page opened before the deploy, and a later pull request makes
        the review the only way."""
        if body.review:
            current = catalog.current()
            active = store.active_document("ai_models")[1]
            proposed, _ = replacements.replace(active, body.replacements, current)
            keys = key_sets() if key_sets else {}
            known = [(w["at"], w["says"]) for w in ai_models.warnings(active, current, keys)]
            if any((w["at"], w["says"]) not in known for w in ai_models.warnings(proposed, current, keys)):
                return {"saved": False, "document": proposed, "state": models_state(proposed, current)}

        def update(document: dict[str, Any], kept: catalog.Catalog | None) -> tuple[dict[str, Any], str]:
            proposed, note = replacements.replace(document, body.replacements, kept)
            refuse_extra("ai_models", proposed)
            return proposed, note

        try:
            with pool().connection() as conn:
                saved = store.change(conn, "ai_models", who, update)
        except ConfigError as err:
            # A rule of the whole version can reject an otherwise valid pick. Show it beside the chosen row.
            if len(body.replacements) == 1:
                old = next(iter(body.replacements))
                raise inbound.Refused([f"{old}: {reason}" for reason in err.reasons]) from err
            raise inbound.Refused(err.reasons) from err
        changed("ai_models", saved, who)
        if on_replaced:
            on_replaced({old: new for old, new in body.replacements.items() if new}, saved, who)
        return {**saved, "saved": True, "state": models_state(saved["document"], catalog.current())}

    @api.get(
        "/v1/config/classifiers",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the engines the router's classifier can use, with their models.",
                ("which classifier engines are there", "list the classifiers", "what can the router classify with"),
            )
        ),
    )
    def classifiers(who: str = Depends(operator)) -> dict:
        """Every engine the router's classifier can name, with the models each offers."""
        return {"engines": classifier_engines()}

    @api.post(
        "/v1/config/skills/read",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It reads uploaded files or a git source Muxxy cannot take by voice: use the Skills tab of the Configuration page."
            )
        ),
    )
    def read_skill(body: SkillIn, who: str = Depends(operator)) -> dict:
        """A skill as an import would take it, for an admin to read before saving: its name, description,
        source and every file. Saving is a new version of the skills kind (PUT /v1/config/skills)."""
        if body.files is not None:
            name, skill = skills.from_files(body.files, {"kind": "upload", "by": who})
        elif body.url:
            name, skill = skills.from_git(body.url.strip(), (body.ref or "").strip() or None, body.path)
        else:
            raise skills.SkillError("give a git url, or the skill's files")
        if name in skills.locked():
            raise skills.SkillError(
                f"{name} is locked: it ships with Muxxy and nothing imported may take its name. "
                f"Give the imported skill another name, or change {name} with a pull request to "
                f"config/skills/{name}/"
            )
        return {"name": name, "skill": skill}

    @api.get(
        "/v1/config/skills/source",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists a git repository's branches, tags and skill folders, for the skill import.",
                (
                    "what skills are in this repository",
                    "list the branches for a skill import",
                    "look inside a skill repository",
                ),
                takes={"url": spoken.Input.words(), "ref": spoken.Input.words()},
            )
        ),
    )
    def skill_source(
        url: str = Query(max_length=500),
        ref: str | None = Query(default=None, max_length=200),
        who: str = Depends(operator),
    ) -> dict:
        """A git repository's branches, tags and default branch, and its directories that hold a SKILL.md at ref
        (the default branch when empty), for the import form to offer. Reads the repository as it is now."""
        return skills.git_source(url.strip(), (ref or "").strip() or None)

    @api.get(
        "/v1/config/{kind}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It returns a whole configuration document: use the Configuration page to read one. GET /v1/config says each "
                "one's version and who edited it.",
                never=spoken.Never.TOO_LONG,
            )
        ),
    )
    def read(kind: str, who: str = Depends(operator)) -> dict:
        with pool().connection() as conn:
            return store.active(conn, kind_or_404(kind))

    @api.get(
        "/v1/config/{kind}/versions",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It returns each version's whole document: use the Configuration page to see its versions.",
                never=spoken.Never.TOO_LONG,
            )
        ),
    )
    def history(kind: str, who: str = Depends(operator)) -> dict:
        with pool().connection() as conn:
            store.active(conn, kind_or_404(kind))
            return {"versions": store.versions(conn, kind)}

    @api.put(
        "/v1/config/{kind}",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It saves a whole document, which may hold a key, a token or a password: use the Configuration page."
            )
        ),
    )
    def save(kind: str, body: SaveIn, who: str = Depends(operator)) -> dict:
        refuse_extra(kind_or_404(kind), body.document)
        try:
            with pool().connection() as conn:
                saved = store.save(conn, kind_or_404(kind), body.document, who, body.note)
        except ConfigError as err:
            raise inbound.Refused(err.reasons) from err
        changed(kind, saved, who)
        return saved

    @api.post(
        "/v1/config/{kind}/rollback",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "A voice cannot name a configuration kind or version: use the Configuration page to roll back."
            )
        ),
    )
    def rollback(kind: str, body: RollbackIn, who: str = Depends(operator)) -> dict:
        try:
            with pool().connection() as conn:
                # The owning service's own check, as a save runs it: a rollback is a save of an older document.
                saved = store.rollback(
                    conn, kind_or_404(kind), body.version, who, body.note, lambda document: refuse_extra(kind, document)
                )
        except LookupError as err:
            raise errors.NotThere(str(err)) from err
        except ConfigError as err:
            raise inbound.Refused(err.reasons) from err
        changed(kind, saved, who)
        return saved

    return api
