# AI models: one page for every model Muxxy uses

Status: steps 1 to 5 exist. The AI models tab holds the allowed models and every job's list, the services
read their models from it, and every job but Find similar goals tries its next model. Step 6 is not
started.

## Why

Muxxy calls a model for ten kinds of job. Their settings are in four places, and a person cannot see them
together:

- Configuration, Router tiers: the coding models and the classifiers.
- Configuration, Planning: the planning model, the status update model and the embedding model.
- Configuration, Task policy: the pull request reviewers.
- `config/planner.json`, which no page edits: the models that draft, improve and size goals and issues, and
  the model that cleans up text before Muxxy posts it. A change needs a deploy.

Other gaps, each read from the code:

- No list says which models this Muxxy may use. A sysadmin picks from every model the library has a price
  for. A user picks from whatever the coding tiers name.
- Six jobs have no model of their own. Splitting an issue, naming a task, judging a plan's gaps and
  diagnosing a failure use the status update model. Next steps uses the narratives model. Changing one
  changes the others, and no page says so.
- Only coding, classifying and pull request review have a second model. Planning has one. A provider outage
  fails every plan.
- A user's models apply to coding tasks only, and Settings offers them as checkboxes, so a user cannot set
  their order.
- Muxxy checks a user's keys against the model's provider for coding tasks only. Sizing an issue calls OpenAI
  for a user who gave only an Anthropic key.

## The page

Configuration gets one tab, **AI models**, in place of Router tiers. It has two parts.

### Allowed models

The sysadmin's list of every model this Muxxy may use, picked from the models the library knows. Each row
shows the model's name, its provider and its price.

Every other model field in the console offers this list and nothing else. Muxxy refuses a save that names a
model outside it. It refuses removing a model that a job still names, and lists those jobs.

### Models for each job

One row for each job. Each row is a numbered list picked from the allowed models. Muxxy tries number 1
first and the next one when it cannot be used.

| Job | What the model does | Shipped list |
|---|---|---|
| Plan a goal | Reads the goal and the code, and writes the plan's tasks | Claude Opus 5.5, then GPT-6 Sol |
| Review a plan | Looks for what is wrong with a plan before anyone approves it | GPT-6 Sol, then Claude Opus 5.5 |
| Choose a task's tier | Reads a task and says how hard it is | OpenAI decisions, then Jev, then Claude Haiku 5.5 |
| Write code, standard tier | Does a task's work | Claude Sonnet 5.5, then GPT-5.6 Luna |
| Write code, complex tier | Does a hard task's work | Claude Opus 5.5, then GPT-6 Sol |
| Review a pull request | Reads the change and gives a verdict | Claude Opus 5.5, then GPT-6 Sol |
| Size an issue | Says whether an issue is small, medium or large | GPT-5.6 Luna, then Claude Haiku 5.5 |
| Write goals and issues | Drafts and titles a goal, improves its text, fills an issue's missing sections, splits an issue, suggests fixes for a plan's gaps | Claude Haiku 5.5, then GPT-5.6 Luna |
| Report on work | Status updates, the Overview report, narratives, next steps, task names, a failure's cause | Claude Haiku 5.5, then GPT-5.6 Luna |
| Clean up text | Rewrites model-written text before Muxxy posts it | Claude Haiku 5.5, then GPT-5.6 Luna |
| Find similar goals | Turns a goal's text into numbers to compare | OpenAI text-embedding-3-small |

Rules the page keeps:

- **Find similar goals has one model and no fallback.** Numbers from two embedding models cannot be
  compared. The row says so.
- **A reviewer is never the model that wrote the work.** The review rows keep that rule: Muxxy skips a
  reviewer of the author's model.
- **A classifier is on a different provider from the ones above it**, so one outage cannot stop two.
- **A tier keeps its own settings on the same page**: its description, its thinking level, which tier is the
  default, and what happens when every model in a tier has failed. Adding a tier adds a "Write code" row.
- **Each job has one profile** from the `Harness profiles` tab, shown beside its list. Plan a goal runs on
  `pi-plan`, the reviews on `pi-review`, and each tier on its own. A person picks a model by its name alone.

## What each user can change

Settings gets **My AI models**: the same rows, for every job the user's own keys pay for. Choose a task's
tier and Find similar goals run on the deployment's keys, so a user does not see them.

For each row a user either follows the sysadmin's list, or sets their own: models from the allowed list, in
their own order. Muxxy skips a model the sysadmin later removes from the allowed list, and marks it on the
user's page.

Muxxy skips a model on a provider the user gave no key for, in every job. Their page marks it and links to
Model keys. When that leaves a job with no model, the job stops with that message.

## How a second model gets tried

ai-api-unified and the gateway need no change.

- **One call (size, write, report, clean up).** The gateway already applies a profile's fallback list and
  allowed list to every call that names the profile. Muxxy registers one profile for each user and job,
  holding the user's key references, the allowed list, and that job's list after its first model. The call
  names the first model and that profile. The gateway moves down the list on an outage, a rate limit, used-up
  quota or a rejected key.
- **A run in a sandbox (plan, write code, review).** A run stays on one model from start to end, as its
  record says. When a run cannot go on with that model, Muxxy's workflow starts it again on the next one in
  the list. It does this today for coding and review, and Plan a goal and Review a plan join it. Muxxy
  decides here because it knows reasons the library does not, such as a run that ended on its spend limit.
- **Choose a task's tier.** As now: the library tries the classifiers in order.
- **A call the deployment pays for** has no user profile, so it runs on the job's first model.

## Storage

One versioned configuration document, `ai_models`, holds every job's list. Each job keeps its own allowed
list beside it (`jobs.<job>.allowed`). The router keeps one allowed list for the classifiers
(`router.allowed`) and one for each coding tier (`router.tiers[].allowed`). The document has no top-level
allowed list. Muxxy saves, checks and rolls it back like the other configuration.

A job's allowed list holds models of its kind. Classifiers pick from the classifier engines and models.
Coding tiers, planning, the reviews, size, write, report and clean up pick from the models a harness run can
use. Find similar goals picks from the embedding models. The page's API sends each job's `known` list, and
the router's, so the console offers only those.

A version saved with the old top-level allowed list is converted when read: each job's list is filled from
the models that job names, and the top-level list is dropped.

On first read Muxxy fills it from what is live: the tiers' models and classifiers, the planning model, the
reviewers, and the five models in `config/planner.json`. Each job's allowed list starts as the models that
job names.
From then on the services read models from this document only. The older fields stay in their documents,
unread, until a later change removes them.

A user's lists sit with their other overrides. Their coding models today move across as they are.

## Checks at save

- Every model a job names is in that job's allowed list. The reason names the job and the model.
- Every model in a job's allowed list is one the library knows for that kind of job.
- Every job has at least one model.
- The profile a job names exists, and has the tool the job needs.
- A user's list holds only allowed models. The sysadmin's save never fails because of a user's list.

## Build order

1. The `ai_models` document, filled from what is live, and the AI models page showing every job. Services
   still read the old fields.
2. Services read the `ai_models` document. Each job that shared another's model reads its own row.
3. Allowed models, enforced at save and in every picker.
4. Fallback for single calls, through a profile for each user and job. The provider key check for every job.
5. Plan a goal and Review a plan try the next model.
6. My AI models in Settings, with order.
