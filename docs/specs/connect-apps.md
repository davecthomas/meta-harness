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
- A goal made in a chat never spends, merges or loosens a guard in a way its owner did not choose.

**Not included.** Pausing, changing, canceling or resuming a goal. The Self-healing system start. Issues assigned to
Muxxy as a source. Choosing Merge for a pull request goal. Choosing YOLO. Answering a question about a task that
loosens a guard. Reviewing a document's findings. Each stays in the console, and the answer links there.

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
- A replan note that starts `About <question>:` also answers that question, including one about loosening a guard.

## Part 1: connect an app and create goals

### Connecting

The app uses OAuth 2.1 as MCP describes it. The edge serves the MCP address, `<console origin>/mcp`, and the sign-in
routes beside it. The first address in `MH_CONSOLE_ORIGIN` is the console origin.

1. The app calls `/mcp` with no token and gets a 401 that points to the metadata documents.
2. The app registers. Muxxy keeps nothing: the client id is a signed token holding the app's name and redirect
   addresses. Muxxy accepts only `https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`
   and `http://localhost` or `http://127.0.0.1` on any port. Another app is one more entry in that list.
3. The app opens the browser at the authorize route, which checks the request and sends it on to a console page,
   `/connect`. The page signs the person in if needed. It is a page of the console because the session cookie is
   `SameSite=Strict`, so the first request that comes from another site carries no session.
4. The page shows the app's name, the host it returns to, who is signed in, and what the app will be able to do. It
   says the name is the app's own claim. For a return to this computer it warns to go on only if the person just
   started this. **Allow** and **Cancel**. Allow is a change like any other, taken only from the console's own address.
5. Allow makes a connection and gives the app a code. The app trades the code for tokens.

### Tokens

- **Code**: works once, for 60 seconds, with the PKCE verifier (S256 only), the same client and the same redirect.
- **Access token**: signed by the edge, one hour, good only for `/mcp`. It names the person and the connection. No
  other route accepts it, and a session or a ticket does not open `/mcp`.
- **Refresh token**: random, replaced at each use, and ends 30 days after its last use. The one before it still works
  for 60 seconds, since an app that lost an answer asks again. Used later than that, it ends the connection.
- The planner keeps connections in one new table: owner, app name, created, last used, ended, and hashes of the
  code and refresh tokens. It never keeps a token. The edge reaches it through service-only routes.
- Every `/mcp` request checks the user list, as every console request does, so a person taken off it is refused at
  once.
- **Settings** lists the person's connected apps with **Disconnect**. A disconnected app cannot refresh, and its
  access token ends within the hour. The button says so.

### Acting as the person

The edge calls the planner with the service key, the person and their role, as it does for the console. A sysadmin's
connection acts as a Muxxy dev, so a chat never holds a sysadmin's access.

### Tools

| Tool | What it does |
|---|---|
| `list_repos` | The repos the person may name in a goal |
| `list_goals` | The person's open goals, with status and link |
| `create_goal` | Makes a goal from one of the five starts |

`create_goal` takes the start, its source, and optionally repos, title, budget, autonomy and the stage to stop after.

- **Budget.** The one named, else the person's saved budget. With neither, nothing is saved and the answer tells the
  app to ask the person for an amount, never to choose one.
- **Autonomy.** The one named, else the saved one. YOLO is refused when named. A saved YOLO becomes Standard, and
  the answer says so.
- **Repos.** The ones named, else the saved ones, else Muxxy picks, where New goal lets it.
- **Starting.** Issues, a document and a description start at once: each waits for an approved plan. A watched label
  and a pull request have no plan to approve, so they are saved not started, and the answer links to the goal to start
  it.
- **Pull request.** Stops after Comment or Build. Merge is refused.
- **Answer.** The goal's name, status, link, budget and autonomy, what happens next, and whatever the planner said.
- The planner's own refusals are passed on as written.
- A create that got no answer is never sent again. The answer says to look in `list_goals` first.

These limits live in the tools, since the planner cannot tell a chat from the console. That is enough because the
access token opens nothing but the tools.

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
- **`plan_again`** costs money. Its description tells the app to say so, with the limit, before calling it. It refuses
  a note that would answer a question about loosening a guard and links to the plan's page.
- **`approve_plan`** is marked as an action that changes things, so an app that asks before such actions asks. Its
  description says to call it only after the person has seen this version and clearly said to approve it. The answer
  says what starts now. An approval can run for minutes, so the tool answers within 40 seconds with how far it got,
  and `get_plan` shows the rest.

**The version.** `PlanIn`, `ReplanIn` and `ApproveIn` gain an optional `version`. When sent, the planner refuses the
change if a newer version exists, and checks it in the same step that saves the edit or claims the approval. The
console sends none and behaves as before. The tools always send one.

**The limit we accept.** Muxxy cannot tell a person's yes from an app's own decision. An app with its prompts turned
off can approve a plan by itself. The budget still caps what it spends, and below Assertive a person still merges.

## Decisions for the builder to keep

- Use the official Python library (`mcp`) for the protocol and the sign-in routes, with no sessions and plain JSON
  answers. It serves both protocol revisions in use from one address. The edge runs as several copies, so nothing may
  be kept in memory.
- Everything the edge adds is new files under `src/meta_harness/edge/`. `app.py` only registers them.
- The address goes through Firebase Hosting, which ends a request at 60 seconds. No tool waits longer than 40.
- Muxxy's own texts, plan text and issue text reach the app as data. Tool descriptions never include them.
- Tokens, codes and hashes are never logged. The log names the person, the tool and how it ended.
- With no Google sign-in (a local stack), `/mcp` acts as `MH_CONSOLE_DEV_IDENTITY`, as the console does.
- `/mcp` refuses a request whose `Origin` is there and is neither the console's nor Claude's.

**Left to the builder.** Tool field names, table and route names, page layout, and how the plan's text is cut.

## Checks

Part 1:

- The whole sign-in works in a test: 401, metadata, register, authorize, Allow, code, token, a tool call, refresh.
- Refused: a redirect not on the list, a wrong verifier, a code used twice or late, a refresh token reused late, a
  session or ticket on `/mcp`, an access token on `/v1`, Allow from another origin, a person off the user list.
- An app the person disconnected cannot refresh. A person sees and ends only their own connections.
- Each of the five starts sends the planner the right goal. The watched label and the pull request are not started.
- No budget anywhere saves nothing. YOLO and Merge are refused. A saved YOLO makes a Standard goal.
- A sysadmin's connection is sent as a Muxxy dev.
- By hand after the deploy, before anyone is told: Claude Code and Claude on the web each connect and create a goal.

Part 2:

- An edit, a replan and an approval that name an old version are refused, also when the newer version lands between
  the read and the save. Without a version, each works as before.
- `edit_plan` keeps every task it does not mention.
- A note that answers a guard question is refused, and the question stays open.
- An approval that outlasts the wait answers with its progress and still finishes.
