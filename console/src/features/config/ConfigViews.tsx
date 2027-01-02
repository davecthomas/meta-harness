import type { ReactNode } from "react";
import { Anchor, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { AUTONOMY, type Autonomy } from "../goals/autonomy";
import { InlineField } from "../../components/InlineField";
import { Facts } from "../../components/ui";
import { MOST_TRIES, REMEDIES, remedySays, remedyTries } from "./remedies";
import { isChanged, setIn, type Path } from "./staging";
import { decimal, money, moneyWhole, percent } from "../../display";
import { TASK_SANDBOX_INFO } from "./advanced";
import type { SpendCeilings } from "./api";
import { Notice } from "../../components/Notice";

// A kind's view edits in place against a staged copy of its document. Every commit stages; nothing saves
// until the operator reviews the changes and saves them as one version.
export interface Staging {
  // The document with the staged changes.
  document: Record<string, any>;
  // The active version's document, which the changes are against.
  original: Record<string, any>;
  // Stages a value at a path; undefined removes it.
  stage: (path: Path, value: unknown) => void;
  // A refused save's reasons about one target (see reasonTarget).
  reasons: (target: string) => string[];
  // Shows the document without a way to change it.
  readOnly?: boolean;
}

// A view of a document that stages nothing.
export function viewOnly(document: Record<string, any>): Staging {
  return { document, original: document, stage: () => undefined, reasons: () => [], readOnly: true };
}

export function changed(s: Staging, path: Path): boolean {
  return isChanged(s.original, s.document, path);
}

// The staging with every change also dropping the settings a kind no longer has (removed), so the next save leaves
// them out. The service ignores them in a stored document.
export function droppingRemoved(s: Staging, removed: readonly string[]): Staging {
  if (!removed.some((key) => key in s.document)) return s;
  return { ...s, stage: (path, value) => s.stage([], withoutRemoved(setIn(s.document, path, value), removed)) };
}

// A document without the settings its kind no longer has.
export const withoutRemoved = (document: Record<string, any>, removed: readonly string[]): Record<string, any> =>
  Object.fromEntries(Object.entries(document).filter(([key]) => !removed.includes(key)));

// Staged as one value: an empty list or text removes the key, so the document says nothing rather than "".
export function stageOptional(s: Staging, path: Path, value: unknown) {
  const empty = value === null || value === "" || (Array.isArray(value) && value.length === 0);
  s.stage(path, empty ? undefined : value);
}

// A setting a profile or a repo may set for itself, or leave to the deployment's: on, off, or as the deployment,
// which leaves the key out so the Advanced setting decides. `deployment`: what the deployment gives now, when known.
export type OwnSetting = "deployment" | "on" | "off";
export function ownChoices(deployment: boolean | null | undefined): { value: OwnSetting; label: string }[] {
  const now = deployment === true ? " (on)" : deployment === false ? " (off)" : "";
  return [
    { value: "deployment", label: `As the deployment${now}` },
    { value: "on", label: "On" },
    { value: "off", label: "Off" },
  ];
}

export function Reasons({ reasons }: { reasons: string[] }) {
  if (!reasons.length) return null;
  return (
    <Notice tone="error" p="xs" action={{ none: "beside" }}>
      <Stack gap={2}>{reasons.map((r) => <Text key={r} size="xs">{r}</Text>)}</Stack>
    </Notice>
  );
}

// The line under Task sandboxes at once: what the server, or each server together, can run, which a save above it is
// refused by.
function ceilingLine(maxSandboxes: number | null, servers: string): string {
  return maxSandboxes
    ? `At most ${maxSandboxes}, the number of task sandboxes ${servers} can run.`
    : "This deployment sets no maximum (MH_MAX_SANDBOXES).";
}

// Settings the task policy no longer has (config/kinds.py check_task_policy ignores them). system_parallel kept
// slots for System health's goals, whose tasks now run in the same slots as every other.
export const TASK_POLICY_REMOVED = ["system_parallel"];

// A row for each remedy the task policy sets (remedies.ts), staged at ["remedies", <name>]: a switch that stages 1
// or 0 for one that is on or off, else a count of tries from 0 to MOST_TRIES. 0 turns a remedy off.
function remedyRows(s: Staging): [string, ReactNode, string][] {
  return REMEDIES.map((remedy) => {
    const tries = remedyTries(s.document, remedy.name);
    const path = ["remedies", remedy.name];
    const shared = { label: remedy.label, changed: changed(s, path), reasons: s.reasons(remedy.name), readOnly: s.readOnly };
    const field = remedy.onOrOff ? (
      <Stack gap={2}>
        <InlineField {...shared} kind="switch" nameByLabel value={tries > 0} switchLabel={tries > 0 ? "On" : "Off"} onCommit={(on) => s.stage(path, on ? 1 : 0)} />
        <Text size="sm" c="dimmed">{remedySays(remedy, tries)}</Text>
      </Stack>
    ) : (
      <InlineField
        {...shared}
        kind="number"
        value={tries}
        min={0}
        max={MOST_TRIES}
        decimalScale={0}
        display={<Text size="sm">{remedySays(remedy, tries)}</Text>}
        onCommit={(v) => s.stage(path, v)}
      />
    );
    return [remedy.label, field, remedy.tip];
  });
}

// A ceiling's amount in a document: what it sets, else the default when known, else none.
function ceilingIn(document: Record<string, any>, key: keyof SpendCeilings, known?: { default: string }): number | null {
  const set = document[key];
  if (set !== undefined && set !== null && set !== "") return Number(set);
  return known ? Number(known.default) : null;
}

// A spend ceiling's row: a dollar amount staged as text to the cent, as the service's examples write it. Emptied,
// the key goes, and the default applies. lowered: what a staged amount below the saved one also does, said under
// the field before the save.
function ceilingRow(s: Staging, key: keyof SpendCeilings, label: string, per: string, tip: string, ceilings?: SpendCeilings | null, lowered?: string): [string, ReactNode, string] {
  const known = ceilings?.[key];
  const set = s.document[key];
  const amount = set === undefined || set === null || set === "" ? null : Number(set);
  const shown = amount !== null ? `${money(amount)} ${per}` : known ? `${money(known.default)} ${per}, the default` : "The default";
  const now = ceilingIn(s.document, key, known);
  const saved = ceilingIn(s.original, key, known);
  const lower = lowered && now !== null && saved !== null && now < saved;
  return [
    label,
    <Stack gap={2}>
      <InlineField
        kind="number"
        label={label}
        value={amount}
        decimalScale={2}
        unit="dollars"
        allowEmpty
        display={<Text size="sm" fw={600}>{shown}</Text>}
        changed={changed(s, [key])}
        reasons={s.reasons(key)}
        readOnly={s.readOnly}
        onCommit={(v) => {
          if (v !== null && v <= 0) return `Set an amount above ${moneyWhole(0)}`;
          if (v !== null && known && v > Number(known.most)) return `At most ${moneyWhole(known.most)}`;
          s.stage([key], v === null ? undefined : decimal(v, 2));
        }}
      />
      {lower && <Text size="sm" c="orange">{lowered}</Text>}
    </Stack>,
    known ? `${tip} Up to ${moneyWhole(known.most)}.` : tip,
  ];
}

// The reviewers are under AI models. overage: Default overage for a new goal, on Advanced, in percent; null when it is
// not known, and the budget policy's line then names the setting.
// autoscale: whether Muxxy adds and removes servers by itself. What they hold together is then the limit, and Task
// sandboxes at once shows it. servers: how many servers run task sandboxes.
export function TaskPolicyView({ policy, maxSandboxes, servers = 1, autoscale = false, staging, ceilings, overage = null }: { policy: Record<string, any>; maxSandboxes: number | null; servers?: number; autoscale?: boolean; staging?: Staging; ceilings?: SpendCeilings | null; overage?: number | null }) {
  const s = droppingRemoved(staging ?? viewOnly(policy), TASK_POLICY_REMOVED);
  const doc = s.document;
  const atOnce = autoscale ? (maxSandboxes ?? doc.max_parallel) : doc.max_parallel;
  const theServers = servers === 1 ? "the server" : "the servers";
  return (
    <Facts
      items={[
        [
          "Task sandboxes at once",
          <Stack gap={2}>
            <InlineField
              kind="number"
              label="Task sandboxes at once"
              value={atOnce ?? null}
              min={1}
              max={maxSandboxes || undefined}
              decimalScale={0}
              display={<Text size="sm" fw={600}>{atOnce}, across all goals</Text>}
              changed={changed(s, ["max_parallel"])}
              reasons={s.reasons("max_parallel")}
              readOnly={s.readOnly || autoscale}
              onCommit={(v) => s.stage(["max_parallel"], v)}
            />
            <Text size="sm" c="dimmed">
              {autoscale ? <>Auto-scaling sets this to what {theServers} can run. Turn it off on <Anchor component={Link} to="/sysadmin/scale" size="sm">Scale and cost</Anchor> to set it here.</> : ceilingLine(maxSandboxes, theServers)}
            </Text>
          </Stack>,
          `${TASK_SANDBOX_INFO} This is the most in use at the same time. Each run uses one. A task between its runs uses none.`,
        ],
        [
          "Modes users may pick",
          <InlineField
            kind="checkboxes"
            label="Modes users may pick"
            // With none named, every level but YOLO is offered (config/kinds.py, DEFAULT_AUTONOMY_MODES).
            value={Array.isArray(doc.autonomy_modes) && doc.autonomy_modes.length ? doc.autonomy_modes : ["ask", "standard", "full"]}
            data={(Object.keys(AUTONOMY) as Autonomy[]).map((value) => ({ value, label: `${AUTONOMY[value].label}. ${AUTONOMY[value].says}` }))}
            changed={changed(s, ["autonomy_modes"])}
            reasons={s.reasons("autonomy_modes")}
            readOnly={s.readOnly}
            onCommit={(v) => {
              if (!v.length) return "Offer at least one mode";
              s.stage(["autonomy_modes"], (Object.keys(AUTONOMY) as Autonomy[]).filter((m) => v.includes(m)));
            }}
          />,
          "Which levels of autonomy users may choose for a goal.",
        ],
        [
          "Budget policy",
          <Stack gap={2}>
            <InlineField
              kind="switch"
              label="Budget policy"
              value={doc.budget_policy !== "track"}
              switchLabel={doc.budget_policy !== "track" ? "Stop at budgets and spend limits" : "Track spend only"}
              changed={changed(s, ["budget_policy"])}
              reasons={s.reasons("budget_policy")}
              readOnly={s.readOnly}
              onCommit={(stop) => s.stage(["budget_policy"], stop ? "block" : "track")}
            />
            <Text size="sm" c="dimmed">
              {doc.budget_policy !== "track"
                ? `A task stops at its spend limit. A goal stops when it has spent its budget plus its allowed overage, which is ${overage === null ? "the default overage on Advanced" : percent(overage)} unless the goal sets another.`
                : "Muxxy records spend but does not stop a goal at its budget or a task at its own spend limit. A task still stops at the most any one task may spend. This applies to tasks that start after you save. A running task keeps its limit."}
            </Text>
          </Stack>,
          "Whether Muxxy stops work at budgets and spend limits or only records spend.",
        ],
        ceilingRow(
          s,
          "max_goal_usd",
          "Most one goal may spend",
          "per goal",
          "The highest budget any goal may have. For a goal that watches a label, it caps the budget per month.",
          ceilings,
          "A lower amount also cuts the budget of every goal above it, including goals that are running now.",
        ),
        ceilingRow(s, "max_task_usd", "Most one task may spend", "per task", "The highest spend limit any task may have, whatever its issue or its size sets.", ceilings),
        [
          "Writing pass",
          <Stack gap={2}>
            <InlineField
              kind="switch"
              label="Writing pass"
              value={doc.writing_pass !== false}
              switchLabel={doc.writing_pass !== false ? "Check text before Muxxy posts it" : "Post text unchecked"}
              changed={changed(s, ["writing_pass"])}
              reasons={s.reasons("writing_pass")}
              readOnly={s.readOnly}
              onCommit={(on) => s.stage(["writing_pass"], on ? undefined : false)}
            />
            <Text size="sm" c="dimmed">
              {doc.writing_pass !== false
                ? "Muxxy checks pull request descriptions, reviews, comments and plan issues against the writing skill before it posts them. It tries one rewrite of a text that fails the check."
                : "Muxxy posts text without checking or rewriting it. It still tells each run to follow the writing skill itself."}
            </Text>
          </Stack>,
          "Whether Muxxy checks the text it posts against the writing skill first.",
        ],
        [
          "Credential redaction",
          <Stack gap={2}>
            <InlineField
              kind="switch"
              label="Credential redaction"
              value={doc.credential_redaction === true}
              switchLabel={doc.credential_redaction === true ? "Replace credentials in what is posted" : "Post text as it is"}
              changed={changed(s, ["credential_redaction"])}
              reasons={s.reasons("credential_redaction")}
              readOnly={s.readOnly}
              onCommit={(on) => s.stage(["credential_redaction"], on ? true : undefined)}
            />
            <Text size="sm" c="dimmed">
              {doc.credential_redaction === true
                ? "Before Muxxy posts a text, it replaces access tokens, API keys, private keys, passwords in a URL and Muxxy's own secrets with [redacted]. It does not look for personal data: names, email addresses and phone numbers stay as written."
                : "Off. Muxxy posts text as written. When this is on, Muxxy replaces tokens, keys and passwords. It never looks for personal data."}
            </Text>
          </Stack>,
          "Whether Muxxy replaces tokens, keys and passwords in the text it posts.",
        ],
        [
          "Fix rounds",
          <InlineField
            kind="number"
            label="Fix rounds"
            value={doc.review?.max_rounds ?? null}
            min={0}
            decimalScale={0}
            display={<Text size="sm">Up to {doc.review?.max_rounds} rounds of fixes after a review. Then the pull request waits for a person.</Text>}
            changed={changed(s, ["review", "max_rounds"])}
            reasons={s.reasons("max_rounds")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["review", "max_rounds"], v)}
          />,
          "How many rounds of fixes a pull request gets after a review.",
        ],
        ...remedyRows(s),
        [
          "Wait before a fix run",
          <InlineField
            kind="number"
            label="Wait before a fix run"
            value={doc.review?.hold_minutes ?? 0}
            min={0}
            decimalScale={0}
            suffix=" minutes"
            display={
              <Text size="sm">
                {doc.review?.hold_minutes
                  ? `${doc.review.hold_minutes} minutes: after a review asks for changes, a person has this long to dismiss findings before the fix run starts`
                  : "None: the fix run starts as soon as a review asks for changes"}
              </Text>
            }
            changed={changed(s, ["review", "hold_minutes"])}
            reasons={s.reasons("hold_minutes")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["review", "hold_minutes"], v ?? 0)}
          />,
          "How long a person has to dismiss findings before a fix run starts.",
        ],
      ]}
    />
  );
}
