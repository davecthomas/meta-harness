# Create and approve goals from an AI app

## Why

People often work out what they need in a chat with an AI app such as Claude Code. Starting that work in Muxxy means
opening the console and typing it again. With this built, a person connects Muxxy to their app once, asks for a goal
in the chat, reads its plan there, changes it and approves it.

## What we want

- A person adds one address to their app, signs in with Google in their browser and presses **Allow**.
- From the chat they can create a goal from any of New goal's five starts: issues, a document, a description, a watched
  label or a pull request. They can also read a goal's plan, edit it, plan it again with a note and approve it.
- Everything they do is theirs: their name, their model keys, their repos, their access.
- What a chat can spend and merge is held to limits its owner set in the console.

**Not included.** Pausing, changing, canceling or resuming a goal. The Self-healing system start. Issues assigned to
Muxxy as a source. Choosing Merge for a pull request goal. Choosing Assertive or YOLO. A budget above the saved one.
Answering a question about a task that loosens a guard. Reviewing a document's findings. Planning a goal again once its
work has started. Each stays in the console, and the answer links there.

**What would make this a failure.** Someone who never pressed Allow can act as a person. A goal spends with no budget
its owner chose. An approval covers a plan its owner has not read.

## Approaches

| Way | For | Against |
|---|---|---|
| **A Muxxy address with browser sign-in (chosen)** | One step to connect. Works in Claude Code and in Claude on the web, desktop and phone. No key to copy | The most sign-in code |
| A key made in Settings and pasted into the app | Less code | People keep and leak long-lived keys. Each app needs setup by hand |
| A program each person runs (`mh mcp`) | Least code | Needs an install and an operator key, which the console's users do not have. Does not work in Claude on the web |

The owner chose the first, chose approving in the chat over a link to the console, and agreed to build it in two parts.

## How it works today

- The edge (`src/meta_harness/edge/app.py`) is the only way in. It accepts a session cookie from Google sign-in and
  takes a change only from the console's own address. It has no database.
- `POST /v1/goals` makes every kind of goal. New goal fills in the person's saved budget and autonomy
  (`GET /v1/me/settings`); the route does not. A goal with no `max_usd` has no total cap.
- A watching goal and a pull request goal start with a plan already approved, so they work at once.
- `GET` and `PUT /v1/goals/{id}/plan`, `POST .../replan` and `POST .../approve` read, edit, plan again and approve.
  None names the version the person read: an edit replaces, and an approval takes, whichever is newest.
- `planning.approve` reads the newest plan again after the approval is claimed, so a version saved in between is the
  one approved.
- A replan note that starts `About <question>:` also answers that question, including one about loosening a guard.
- Under the task policy's `track`, no goal's budget stops anything.

## Part 1: connect an app and create goals

### Connecting

The app uses OAuth 2.1 as MCP describes it. The edge serves the MCP address, `<console origin>/mcp`, and the sign-in
routes beside it. The first address in `MH_CONSOLE_ORIGIN` is the console origin.

1. The app calls `/mcp` with no token and gets a 401 that points to the metadata documents.
2. The app registers. Muxxy keeps nothing: the client id is a signed value holding the app's name and redirect
   addresses. The edge has its own register route for this, since the library makes a random id and expects it to be
   stored. It takes only public clients, which hold no secret. Muxxy accepts only `https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`
   and `http://localhost` or `http://127.0.0.1`, whose port is ignored, as Claude Code picks a new one each time.
   Another app is one more entry in that list.
3. The app opens the browser at the authorize route, which checks the request, seals it into one signed value good for
   10 minutes, and sends that on to a console page, `/connect`. Allow takes only that value, so a link someone else
   wrote cannot send the code to them. The page signs the person in if needed. It is a page of the console because the
   session cookie is `SameSite=Strict`, so the first request that comes from another site has no session.
4. The page shows the app's name, the host it returns to, who is signed in, and what the app will be able to do. It
   says the name is the app's own claim. It has the switch for goals that merge themselves (below), as Settings does.
   For a return to this computer it warns to go on only if the person just
   started this. **Allow** and **Cancel**. Allow is a change like any other, taken only from the console's own address.
5. Allow makes a connection and gives the app a code. The app trades the code for tokens.

### Tokens

- **Signing.** Every signed value here uses a key derived from `MH_SESSION_KEY` under its own label, never that key
  itself, and names its kind, which each reader requires. `session_claims` reads a token with no `scope` as a session,
  so one signed with the session key would open the whole console.
- **Code**: works once, for 60 seconds, with the PKCE verifier (S256 only), the same client and the same redirect.
- **Access token**: signed by the edge, one hour, good only for `/mcp`. It names the person and the connection. No
  other route accepts it, and a session or a ticket does not open `/mcp`.
- **Refresh token**: replaced at each use, and ends 30 days after its last use. The one before it still works for 60
  seconds and gives the same successor, since an app may lose an answer or refresh twice at once. The successor is
  worked out from the old token with a server key. Used later than that, the old one ends the connection. It works only
  for the client that traded the code.
- The planner keeps connections in one new table: owner, app name, created, last used, ended, and hashes of the
  code and refresh tokens. It never keeps a token. The edge reaches it through service-only routes.
- Every `/mcp` request checks the user list, as every console request does, and asks the planner whether the
  connection still stands. When the planner cannot answer, the request is refused with "try again".
- **Settings** lists the person's connected apps with **Disconnect**, which works at once. Ending a person's access to
  Muxxy ends their connections too, so adding them back does not bring those back.

### Acting as the person

The edge calls the planner with the service key, the person and their role, as it does for the console. A sysadmin's
connection is sent as a Muxxy dev, so it reads and changes nothing only a sysadmin may. The goal is still a sysadmin's,
and the merge rules read its owner, not the request's role. That is one reason a chat starts a goal that merges by itself
only where the person turned that on (below).

The tools reach only goals the person owns. A Muxxy dev's role also reads their team's goals, and the tools leave those
out.

### Tools

| Tool | What it does |
|---|---|
| `list_repos` | The repos the person may name in a goal |
| `list_goals` | The person's own open goals, with status and link |
| `create_goal` | Makes a goal from one of the five starts |

`create_goal` takes the start, its source, and optionally repos, title, budget, autonomy and the stage to stop after.

- **When an app uses Muxxy.** Claude can fix an issue or review a pull request itself, so the server tells an app to
  start new work in Muxxy only when the person names Muxxy, or has said before that such work goes to it. A follow-up
  on a goal already in the chat needs no name. The first sentence of each tool's description names
  Muxxy, since an app may have other tools for repos and plans.
- **Budget.** The saved one, or a lower one named in the chat. A higher one is refused, with a link to Settings. With
  none saved, the goal is refused whatever amount the app sends, with a link to Settings: nothing shows that the
  person chose the amount. Under `track`, every start is refused, as a watch is today, since no budget would hold.
- **How many.** A person's apps may create at most 10 goals in 24 hours. Each may start a paid planning run, and an app
  can repeat itself.
- **Autonomy.** Chill or Standard: the one named, else the saved one. Assertive and YOLO are refused when named, since
  both merge with nobody asked. A saved Assertive or YOLO becomes Standard, and the answer says so, with a
  link to the switch. The person can
  raise it in the console, or let their apps use those levels (below).
- **Repos.** The ones named, else the saved ones, else Muxxy picks, where New goal lets it.
- **Starting.** Issues, a document and a description start at once: each waits for an approved plan. A watched label
  and a pull request have no plan to approve, so they are saved not started, and the answer links to the goal to start
  it.
- **Pull request.** Stops after Comment or Build. Merge is refused unless the person allowed it (below).
- **Answer.** The goal's name, status, link, budget and autonomy, what happens next, and whatever the planner said.
- The planner's own refusals are passed on as written.
- A create that got no answer is never sent again, a deploy's restart included (`retrying.ONCE`). The answer says to
  look in `list_goals` first. An edit, a new planning run and an approval are sent once too.

These limits live in the tools. That is enough because the access token opens nothing but the tools.

### What the history says

The edge sends the planner the name the app gave itself with each call (`X-MH-App`), and passes on no such header from a
browser. Each event of the person's that a call records carries the name as its `app` tag: a goal created, a plan edited,
a plan approved, a note added. The goal, the plan version and the approval keep it too, so the console says "ana@example.com,
using Claude". What the planner does under its own name is no app's. A local stack has no sign-in, so it says "a local app".

`app_connected` is recorded when the app trades its code, and `app_disconnected` when the person presses Disconnect. Both
name the person and the app.

### Goals that merge themselves

Settings, under Connected apps, has a switch: **Let connected apps merge pull requests, and create and approve goals that merge themselves**. The
Allow page has it too, so a person who works in those levels can turn it on as they connect. Pressing Allow alone never
turns it on. It is off until the person turns it on, and it covers every app they connect. It is `apps_may_merge` in their own settings
(`planner/settings.py`). An app cannot set it, since its token opens only the tools, and each change to it is recorded.

With it on, an app may merge pull requests (part 4), and:

- `create_goal` takes Assertive and YOLO, uses a saved one as it is, and takes Merge as a pull request's stop. A pull
  request goal still stops after Build when no stop is named.
- `approve_plan` approves for a goal that merges by itself.
- Every other limit stays: a budget that stops the goal, the saved budget as the most, ten goals a day, and the levels
  the sysadmin offers.

With it off, `edit_plan` and `plan_again` also refuse a YOLO goal. Such a goal approves its own plan, so an app's change to
it would merge with nobody asked.

What the person accepts: Muxxy cannot tell their words from text the app read somewhere. With this on, such text can
become merged code, and on a repo that deploys on merge, deployed code. For a sysadmin that includes Muxxy's own repo.

## Part 2: read, change and approve a plan

| Tool | What it does |
|---|---|
| `get_plan` | The plan and its version, or what the goal is doing or waiting for when there is none yet |
| `edit_plan` | Changes, adds or removes tasks, and changes what happens to an existing issue |
| `plan_again` | Starts a new planning run with a note |
| `approve_plan` | Approves one version |

- **`get_plan`** gives the tasks in order with what each waits for, the decision on each existing issue, open
  questions, why the plan cannot be approved, any review findings, what the plan may cost, and the limit of one more
  planning run. Task text is cut in the list; naming a task gives all of it. Muxxy cannot message a chat, so the
  person asks again or the app checks.
- **`edit_plan`** takes only the changes and applies them to the version it names. A task it does not mention stays.
- **`plan_again`** costs money. Its description tells the app to say so, with the limit, before calling it. It works
  only while the plan waits for approval, since planning a started goal again holds up its work. The planner
  knows an app asks (below), and then never reads the note as an answer to a question.
- **`approve_plan`** is marked as an action that changes things, so an app that asks before such actions asks. Its
  description says to call it only after the person has seen this version and clearly said to approve it. The answer
  says what starts now. An approval can run for minutes, so the tool answers within 40 seconds with how far it got,
  and `get_plan` shows the rest.

**The version.** `PlanIn`, `ReplanIn` and `ApproveIn` gain an optional `version`, which the tools always send. When it
is sent and a newer version exists, the planner refuses:

- an edit, in the transaction that saves it;
- an approval, in the update that claims it, and again in `planning.approve`, which takes the claimed version and stops
  when the newest is another. A version saved after the claim is then never approved unread;
- a replan, as it starts. Nothing is approved there, so one check is enough.

The console sends none and behaves as before.

**Where a chat cannot approve.** A goal with no budget, a Muxxy that only tracks spend, and a goal that merges its pull
requests by itself, unless the person allowed that. The limit below is accepted only because a budget caps the spend
and a person merges. Where either is not so, the tool refuses and links to the goal in Muxxy.

**The limit we accept.** Muxxy cannot tell a person's yes from an app's own decision. An app with its prompts turned
off can approve a plan by itself. The budget caps what it spends, and a person still merges each pull request.

A task the app adds or rewrites with `edit_plan` raises no question about loosening a guard, since only a planning run
asks those. The same is true of an edit on the Plan tab today. The review of the pull request and the person who merges
it are what catch it.

## Part 3: see where each task stands

| Tool | What it does |
|---|---|
| `get_progress` | Each task of a goal, with its status, pull request, what it waits for, and why it stopped |

It passes on what the goal's Board shows: the planner's `GET /v1/goals/{goal_id}/issues`, where `planner/board.py`
decides each task's column and line. So a chat and the Board say the same. What needs the person comes first. The tool
only reads. Muxxy cannot message a chat, so the person asks again or the app checks. To retry, answer or merge, the
person opens the task's link in Muxxy.

## Part 4: merge a pull request

| Tool | What it does |
|---|---|
| `merge_pull_request` | Presses Merge on one task's pull request |

It works only when the person turned on **Let connected apps merge pull requests, and create and approve goals that
merge themselves**, and only where Needs you offers them that Merge now. A change to Muxxy's own repo that waits for an
approval is read and approved in Muxxy. The press is sent once. This replaces the earlier limit that a person merges
each pull request, for people who turn the setting on.

## Decisions for the builder to keep

- Use the official Python library (`mcp`) for the protocol and the sign-in routes, with no sessions and plain JSON
  answers. It serves both protocol revisions in use from one address. The edge runs as several copies, so nothing may
  be kept in memory.
- Everything the edge adds is new files under `src/meta_harness/edge/`. `app.py` only registers them.
- **The address is decided in one place.** It goes through Firebase Hosting. Nothing in Muxxy sends an `Authorization`
  header through it today, and only a deployed edge can show that the header arrives and that a 401's
  `WWW-Authenticate` comes back. Check both by hand right after the first deploy, before anyone is told. If either
  fails, `/mcp`, the metadata and the token routes move to the edge's own Cloud Run address (`MH_STREAM_ORIGIN`) by a
  change in that one place, and only the Allow page stays on the console's.
- Firebase Hosting ends a request at 60 seconds. No tool waits longer than 40.
- Apps register themselves (dynamic registration). The newest protocol revision prefers that Muxxy fetch a document
  from the app's maker. Claude supports both, and registering needs no outbound fetch of an address a stranger sends.
- Muxxy's own texts, plan text and issue text reach the app as data. Tool descriptions never include them.
- Tokens, codes and hashes are never logged. The log names the person, the tool and how it ended.
- With no Google sign-in (a local stack), `/mcp` acts as `MH_CONSOLE_DEV_IDENTITY`, as the console does.
- `/mcp` refuses a request whose `Origin` is there and is neither the console's nor Claude's.

**Left to the builder.** Tool field names, table and route names, page layout, and how the plan's text is cut.

## Checks

Part 1:

- The whole sign-in works in a test: 401, metadata, register, authorize, Allow, code, token, a tool call, refresh.
- Refused: a redirect not on the list, a wrong verifier, a code used twice or late, a refresh token reused late, a
  session or ticket on `/mcp`, Allow from another origin, Allow with a request the edge did not seal, a client with a
  secret, a person off the user list.
- An access token, a client id and a sealed request each open nothing on `/v1`, sent as a bearer header, as the
  `__session` cookie and as `?ticket=`.
- Two refreshes with one token inside 60 seconds give the same successor.
- An app the person disconnected is refused at its next call. A person sees and ends only their own connections.
- Each of the five starts sends the planner the right goal. The watched label and the pull request are not started.
- No saved budget makes no goal, with or without an amount from the app. A budget above the saved one, `track`, an eleventh goal in a day, Assertive, YOLO
  and Merge are refused. A saved Assertive or YOLO makes a Standard goal.
- A Muxxy dev's tools show and change no goal another person owns.
- A sysadmin's connection is sent as a Muxxy dev.
- By hand after the deploy, before anyone is told: Claude Code and Claude on the web each connect and create a goal.

- Connecting and disconnecting are recorded. A goal, a plan edit and an approval made from an app name it, and the
  person's own do not.

Part 2:

- An edit, a replan and an approval that name an old version are refused. So is an approval when a newer version is
  saved after its claim. Without a version, each works as before.
- `edit_plan` keeps every task it does not mention.
- A note worded as an answer to a guard question leaves the question open.
- `plan_again` on a goal whose work has started is refused.
- An approval that outlasts the wait answers with its progress and still finishes.

Part 3:

- Every column of the Board has its place in `get_progress`, and what needs the person comes first.
- A task that waits names the unfinished issues it waits for. A task that stopped says why and what to do.
- The tasks of a goal the person does not own are never read.
