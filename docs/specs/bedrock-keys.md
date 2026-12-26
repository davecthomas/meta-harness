# Amazon Bedrock works like Muxxy's other model providers

## Why

Some people get their AI models through their company's AWS account. They can't use Muxxy with them. Settings takes a
key from Anthropic, OpenAI, Google and TypeSafe, and none from AWS.

The HTTP Gateway can already call Bedrock with a person's own AWS key. The missing work is in Muxxy.

A Bedrock credential is not one API key. The gateway takes an AWS access key as JSON, with these fields:

```json
{"access_key_id": "AKIA...", "secret_access_key": "...", "region": "us-east-1"}
```

It does not take the separate "Bedrock API key" that AWS also offers.

## Rules for every part

- **The gateway makes every call to AWS.** Muxxy gets no AWS library: no `boto3`, no `botocore`, and no `bedrock` extra
  of `ai-api-unified`.
- **Muxxy never reads or changes permissions in AWS.** It shows the policy a key needs as text to copy. An AWS admin
  adds it in AWS. Muxxy learns whether a key works only by making one small model call.
- **An AWS secret never leaves the secret store.** It is not in Postgres, a log, an event, an error or an answer to the
  browser. It never enters a sandbox.
- **The provider has two names.** The gateway's model list calls it `bedrock`. A model profile and a user's key call it
  `aws`. People read "Amazon Bedrock" for both.

## Part 1: Muxxy knows which key a Bedrock model needs

- `routing.provider_of` answers `aws` for the engines `bedrock` and `anthropic`. The gateway's `anthropic` engine runs
  Claude on Bedrock, and today Muxxy takes it for one that needs an Anthropic key. Today `bedrock` counts as needing
  no key, so a run would start and the gateway would refuse it.
- `user_keys.PROVIDERS` gains `aws`, last. Its name in `user_keys.NAMES` is "Amazon Bedrock".
- **The same model is the same model on either provider.** `claude-opus-5-6` and `us.anthropic.claude-opus-5-6` are one
  model, so neither may review the other's work. Add `routing.plain_name(model)`. It drops a Region prefix (`us.`,
  `eu.`, `apac.`, `global.`), then the maker's `anthropic.`. These compare by it:
  - `review_policy` in `run_service/activities.py`, for the author, the fixer, every committer and each reviewer
  - `ai_models.one_provider`
  - `_may_step_up` in `run_service/workflows.py`, which compares the next tier's first model with this one
- `config/output_limits.json` gets a limit for each Bedrock model Muxxy offers for coding. The rest have none, so the
  coding tiers don't offer them.
  - 64000, as for the same models from Anthropic: `us.anthropic.claude-fable-5-1`, `us.anthropic.claude-fable-5-2`,
    `us.anthropic.claude-haiku-5-5`, `us.anthropic.claude-opus-5`, `us.anthropic.claude-opus-5-5`,
    `us.anthropic.claude-opus-5-6`, `us.anthropic.claude-sonnet-5`, `us.anthropic.claude-sonnet-5-5`,
    `us.anthropic.claude-sonnet-5-6`
  - 128000: `us.amazon.ergo-1.0`

Paths: src/meta_harness/run_service/routing.py, src/meta_harness/run_service/activities.py,
src/meta_harness/run_service/workflows.py, src/meta_harness/config/ai_models.py, src/meta_harness/user_keys.py,
config/output_limits.json, tests

## Part 2: A sysadmin can pick Bedrock models

`catalog.PROVIDER_KEYS` stops a sysadmin from picking a model whose provider has no deployment key, and Bedrock is not
in it yet.

- **The deployment gets its own AWS key.** `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` join the `secrets` list in
  `deploy/terraform/platform/variables.tf`. Both are optional.
  - `deploy/vm/boot.sh` reads them as it reads `TYPESAFE_API_KEY`, and writes the two lines only when both have a value.
    It writes no Region, so the gateway uses its own default, `us-east-1`.
  - `environment.py` declares both as secrets. `PROVIDER_KEYS` counts `bedrock` as set up only when both are set, and
    Google Cloud → Model providers names both.
  - `deploy/README.md` says how to make the AWS user, which policy it needs (Part 3) and where to put the two values.
- **AI models offers Bedrock's text models.** `catalog.ENGINES["completions"]` gains `bedrock`. Not every one can do
  every job, so each job offers only those that can:
  - **A job of single calls** (a `Job` with no `tool`, such as Size an issue) offers only Bedrock models that give
    structured answers. `ai.ask` calls the gateway's `/v1/structured`. From gateway 3.5.0 that works for Claude 5, Ergo,
    DeepSeek V3.2, Qwen and GLM on Bedrock. The gateway still refuses it for Nova and DeepSeek R1. The gateway's list
    marks each model that works with a `classification` use for the engine `bedrock`. `catalog.Model` gains
    `structured`, read from that use, and `ai_models.known_for` and `check` use it.
  - **A job run in a sandbox** (Plan a goal, Review a plan, Review a pull request) offers only Bedrock models with a
    coding output limit, as the tiers do. Such a job needs tools, and DeepSeek R1 has none on Bedrock.
  - A save that breaks either rule is refused: "Size an issue uses bedrock:us.amazon.nova-2-lite-v1:0, which can't do
    this job on Amazon Bedrock. Pick another."
- **A Bedrock call gets at least 160 seconds.** AWS can take about 90 seconds on its first call with a new answer
  format, and then keeps the format for 24 hours. The gateway waits up to 150 seconds. `ai.ask` gives up after 60, so
  for a model whose provider is `aws` it waits at least 160, whatever `timeout` its caller gives.
  - The writing pass keeps its own limit, `PASS_SECONDS`. A text it can't rewrite in time is posted as it was, as now.
  - Firebase Hosting ends a page's request at 60 seconds, so Ask on the Overview page and a question about a task can
    still fail the first time. The service must finish the call even so. AWS then has the format, and asking again
    works.
- **An answer format stays within AWS's limits:** at most 12 optional fields, and 16 fields that take more than one
  type. Agent Chat's largest one (`Invitation.schema` in `chatroom/tools.py`) has exactly 12 optional fields, so it has
  no room for another. No other format has any. A new optional field needs a check against this limit.
- **It leaves out Bedrock models whose name starts with `global.`** AWS may run those in any country. Each one the
  gateway lists has a `us.` twin that stays in US Regions.
- **It leaves Bedrock out of the classifiers**, under both engine names. When the deployment's keys pay, the worker
  runs the classifiers itself through the `ai-api-unified` library. A Bedrock one would need `boto3` there.
- **The one-provider rule applies to Bedrock too** (`ai_models.one_provider`). Once a coding tier has a Bedrock model,
  each tier needs one, and Review a pull request needs a second one to review it. A person with only an AWS key can then
  run every tier. The existing messages already say what to add. The rule doesn't cover jobs of single calls, for
  Bedrock or for any other provider.

Paths: src/meta_harness/config/catalog.py, src/meta_harness/config/ai_models.py, src/meta_harness/environment.py,
deploy/terraform/platform/variables.tf, deploy/vm/boot.sh, deploy/README.md, console/src/features/admin,
console/src/features/help/topics.ts, tests

## Part 3: A person saves an AWS key in Settings

### What the page shows

Amazon Bedrock is the last provider under **Model keys**, in Settings and in new user setup. It is a new file,
`console/src/features/keys/AwsKeyRow.tsx`, which `ModelKeysSection` draws for `aws`.

With no key saved, top to bottom:

- "Amazon Bedrock", marked Optional
- "Bedrock takes an AWS access key, which has two parts. A Bedrock API key doesn't work here."
- **Access key ID**, with the placeholder "Starts with AKIA"
- **Secret access key**, a password field with the eye, with the placeholder "Paste the secret"
- **AWS Region**, a list the service serves: us-east-1 (N. Virginia), us-east-2 (Ohio) and us-west-2 (Oregon). It
  starts on us-east-1. Only US Regions are offered, since the Claude models the gateway lists on Bedrock run there.
- **Save**, off until both key fields have text
- "Show the permissions this key needs", which opens the text below and becomes "Hide the permissions this key needs"

The permissions text, then the policy, then **Copy policy**:

- "An AWS admin adds this policy to the key's user in AWS. Muxxy only shows it and never changes anything in AWS. The
  admin may also need to turn on each Claude model for the account. Some Claude models also need the account's data
  retention mode set to aws_review. AWS may then keep and review what Muxxy sends them."

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
      "bedrock:GetInferenceProfile",
      "bedrock:GetFoundationModel"
    ],
    "Resource": [
      "arn:aws:bedrock:*::foundation-model/*",
      "arn:aws:bedrock:*:*:inference-profile/*"
    ]
  }]
}
```

With a key saved, the row reads like the others: `*********WXYZ in us-east-1`, with **Replace** and **Remove**. The
four characters are the end of the access key ID. Replace asks for all three fields again, since the secret never comes
back. A failed save opens the permissions text.

A sysadmin with no key of their own sees "The deployment's key" only when the deployment has an AWS key. If it has
none, they see the empty fields.

### What the service does

- `PUT /v1/me/keys/aws` takes `{access_key_id, secret_access_key, region}`. The other providers keep `{key}`. The body
  model puts no length or required rule on a field, because FastAPI's own refusal quotes what was sent. The code checks
  each field, and its messages quote none of them.
- A new file, `src/meta_harness/planner/aws_key.py`, checks the fields before anything is stored:
  - The ID is `AKIA` and 16 more capital letters or digits.
  - An ID that starts with `ASIA` is refused: "this is a temporary AWS key, and it will stop working. Paste a key whose
    ID starts with AKIA".
  - The secret passes the existing `user_keys.KEY` check.
  - The Region is one of the three.
- **It then tries the key through the gateway, before it replaces the saved one:**
  1. Write the JSON to a second secret, `<user id>-aws-check`.
  2. Register the model profile `<user id>.aws-check`, which names only that secret.
  3. Make one short call under that profile with a new function, `ai.try_key(work, profile, model)`. It asks
     `/v1/completions` for a few tokens and counts the cost as `ask` does. `ask` itself can't make this call. AWS
     may need 90 seconds to prepare its answer format, and Nova and DeepSeek R1 take none.
  4. Delete that profile and that secret, whatever happened.
- The model it tries is the first Bedrock model AI models uses, since that is what the person's work will run. If none
  is in use, it is the cheapest active Bedrock text model on the allowed list, then the cheapest the gateway lists. The
  code names no model.
- What the answer means, by the gateway's error code. `AiError` gains `code`, so nothing reads it out of a sentence.
  - An answer, an answer cut short, a rate limit (429) or `credential_quota_exhausted`: the key works. Save it.
  - `credential_rejected` or `profile_client_unavailable`: refuse with 422. "Amazon Bedrock didn't accept this key in
    us-east-1, so Muxxy didn't save it. Check both parts of the key, the Region and the permissions below". The gateway
    can't tell a wrong key from missing permissions, so the message names each thing to check.
  - `provider_rejected_request`: refuse with 422, in the same words as `credential_rejected`. AWS answers this way
    when the account's data retention mode rules out the model.
  - Anything else: refuse with 502. "Muxxy couldn't check this key, so it didn't save it. Save it again".
- A key that works is stored as one JSON secret, `<user id>-aws`, by `user_keys.store`. The profile is then registered
  as it is for any other key.
- `planner.user_key` accepts the provider `aws` and gains a nullable `region`. `hint` holds the last four characters of
  the access key ID.
- Removing the key, or ending a person's access, deletes both secrets.
- `needed()` never lists `aws`. Setup would otherwise ask everyone for an AWS key as soon as a sysadmin picked one
  Bedrock model. Every tier still has other providers' models for people without one.

### Help

- "You can save a key for each of Anthropic, OpenAI, Google, TypeSafe (Jev) and Amazon Bedrock." The rest of that
  paragraph stays.
- A new paragraph after it: "Amazon Bedrock takes an AWS access key: an access key ID, a secret access key and an AWS
  Region. Press Show the permissions this key needs, copy the policy and ask an AWS admin to add it to the key's user.
  Muxxy tests the key with one short model call before saving it, and your AWS account pays for that call."

Paths: src/meta_harness/planner/aws_key.py, src/meta_harness/planner/user_keys_api.py, src/meta_harness/user_keys.py,
src/meta_harness/ai.py, src/meta_harness/planner/migrations, console/src/features/keys,
console/src/features/help/topics.ts, tests

## Order

Part 1 comes first. Parts 2 and 3 can then be built at the same time.

## Out of scope

- Bedrock API keys, temporary AWS keys and signing in through an AWS role
- Bedrock's voice, embedding, image and video models
- Regions outside the US
- Saying which account or Region can run a model. AWS limits GLM 5.3 and 5.4 to some accounts, and Qwen3 235B is not in
  us-east-1.
- Setting the account's data retention mode. AWS requires `aws_review` for Opus 5.6, Fable 5.1 and Fable 5.2, unless it
  has approved the account for zero retention. The account's owner decides that in AWS.
- Reading or changing anything in AWS IAM

## Tests

- **Part 1**
  - A run for a person with no AWS key leaves out `bedrock:` and `anthropic:` models. One with only an AWS key keeps
    only those.
  - `claude:claude-opus-5-6` never reviews work by `bedrock:us.anthropic.claude-opus-5-6`, nor the other way round. That
    holds for a fixer and an earlier committer too.
  - The recorded workflow histories still replay.
- **Part 2**
  - With one of the two AWS values missing, AI models refuses a new Bedrock model and names what is missing.
  - The list has `us.` Bedrock text models, no `global.` ones, and no Bedrock classifier.
  - Size an issue offers `bedrock:us.anthropic.claude-haiku-5-5` and `bedrock:us.amazon.ergo-1.0`, and refuses
    `bedrock:us.amazon.nova-2-lite-v1:0`. A coding tier takes the first two. Models from Anthropic, OpenAI and Google
    are offered for the same jobs as before.
  - Review a pull request refuses `bedrock:us.deepseek.r1-v1:0`.
  - `ai.ask` waits at least 160 seconds for a Bedrock model, and as long as before for any other.
  - A question about a task still finishes its call to the gateway after the page's request has ended.
  - Every answer format given to `ai.ask` is within AWS's limits.
  - Muxxy's lock file has neither `boto3` nor `botocore`.
- **Part 3**
  - The check calls `/v1/completions`, with the model that AI models uses first on Bedrock.
  - A working key is stored as the JSON the gateway reads. The check's secret and profile are gone afterwards, also when
    the call fails or is cancelled.
  - A refused key leaves the saved key, its row and its profile as they were.
  - No answer, log line or event holds the secret, including a refusal of a body with a missing or overlong field.
  - Each gateway code above gives the answer it names.
  - With a Bedrock model in a tier, setup is still done for a person who has the other keys and no AWS key.
  - The page saves with all three fields, shows the ID's last four characters and the Region, and opens the permissions
    text on a refusal.
