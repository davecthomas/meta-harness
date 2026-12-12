import { Alert, Stack, Text } from "@mantine/core";
import { AUTONOMY, type Autonomy } from "../goals/autonomy";
import { InlineField } from "../../components/InlineField";
import { Facts } from "../../components/ui";
import { isChanged, type Path } from "./staging";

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

// Staged as one value: an empty list or text removes the key, so the document says nothing rather than "".
export function stageOptional(s: Staging, path: Path, value: unknown) {
  const empty = value === null || value === "" || (Array.isArray(value) && value.length === 0);
  s.stage(path, empty ? undefined : value);
}

export function Reasons({ reasons }: { reasons: string[] }) {
  if (!reasons.length) return null;
  return (
    <Alert color="red" p="xs">
      <Stack gap={2}>{reasons.map((r) => <Text key={r} size="xs">{r}</Text>)}</Stack>
    </Alert>
  );
}

// The line under the parallel limit: the VM's ceiling, less the system health slots, which a save above it is
// refused by.
function ceilingLine(maxSandboxes: number | null, system: number): string {
  if (maxSandboxes && !system) return `At most ${maxSandboxes}, the number of sandboxes this deployment's VM can run. A goal can set a lower number for itself.`;
  return maxSandboxes
    ? `At most ${Math.max(maxSandboxes - system, 0)}: the ${maxSandboxes} sandboxes this deployment's VM can run, less the ${system} kept for system health. A goal can set a lower number for itself.`
    : "This deployment sets no maximum (MH_MAX_SANDBOXES). A goal can set a lower number for itself.";
}

// The slots kept for system health's tasks: the policy's system_parallel when it names one, else systemDefault,
// what the server keeps for a policy that names none (GET /v1/config, default_system_parallel). The console keeps
// no default of its own, so it shows what the scheduler keeps (config/kinds.py, system_parallel). null: the
// server did not say, as an older one during a deploy.
export function systemSlots(doc: Record<string, any>, systemDefault: number | null): number | null {
  return Number.isInteger(doc.system_parallel) && doc.system_parallel >= 0 ? doc.system_parallel : systemDefault;
}

// The reviewers are under AI models.
export function TaskPolicyView({ policy, maxSandboxes, systemDefault = null, staging }: { policy: Record<string, any>; maxSandboxes: number | null; systemDefault?: number | null; staging?: Staging }) {
  const s = staging ?? viewOnly(policy);
  const doc = s.document;
  const kept = systemSlots(doc, systemDefault);
  // The limits below count unknown slots as none: a save above the VM is still refused by the server.
  const system = kept ?? 0;
  return (
    <Facts
      items={[
        [
          "Parallel tasks",
          <Stack gap={2}>
            <InlineField
              kind="number"
              label="Parallel tasks"
              value={doc.max_parallel ?? null}
              min={1}
              max={maxSandboxes ? Math.max(maxSandboxes - system, 1) : undefined}
              decimalScale={0}
              display={<Text size="sm" fw={600}>{doc.max_parallel} at a time, across all goals</Text>}
              changed={changed(s, ["max_parallel"])}
              reasons={s.reasons("max_parallel")}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage(["max_parallel"], v)}
            />
            <Text size="sm" c="dimmed">{ceilingLine(maxSandboxes, system)}</Text>
          </Stack>,
          "How many tasks run at the same time across all goals.",
        ],
        [
          "System health tasks",
          <InlineField
            kind="number"
            label="System health tasks"
            value={kept}
            min={0}
            max={maxSandboxes ? Math.max(maxSandboxes - (doc.max_parallel ?? 0), 0) : undefined}
            decimalScale={0}
            display={<Text size="sm" fw={600}>{kept === null ? "Not known. Reload the page." : kept ? `${kept} at a time` : "None: system health starts no tasks"}</Text>}
            changed={changed(s, ["system_parallel"])}
            reasons={s.reasons("system_parallel")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["system_parallel"], v)}
          />,
          "How many tasks system health's goals run at once, in slots of their own beside the parallel tasks.",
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
                ? "A task stops at its spend limit. A goal stops when it has spent its budget plus its allowed overage, which is 10% unless the goal sets another."
                : "Muxxy records spend but does not stop a goal at its budget or a task at its own spend limit. A task still stops at the most any one task may spend. This applies to tasks that start after you save. A running task keeps its limit."}
            </Text>
          </Stack>,
          "Whether Muxxy stops work at budgets and spend limits or only records spend.",
        ],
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
        [
          "Retry on a stronger model",
          <InlineField
            kind="number"
            label="Retry on a stronger model"
            value={doc.remedies?.retry_stronger ?? 1}
            min={0}
            max={3}
            decimalScale={0}
            display={
              <Text size="sm">
                {(doc.remedies?.retry_stronger ?? 1) === 0
                  ? "Off: a task that could not finish its work waits for you"
                  : `Muxxy runs a task that could not finish its work again on the complex tier, up to ${doc.remedies?.retry_stronger ?? 1} time${(doc.remedies?.retry_stronger ?? 1) === 1 ? "" : "s"}. Then the task waits for you.`}
              </Text>
            }
            changed={changed(s, ["remedies", "retry_stronger"])}
            reasons={s.reasons("retry_stronger")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["remedies", "retry_stronger"], v)}
          />,
          "How many times a task that could not finish runs again on a stronger model.",
        ],
        [
          "Another set of fix rounds",
          <InlineField
            kind="number"
            label="Another set of fix rounds"
            value={doc.remedies?.fix_again ?? 1}
            min={0}
            max={3}
            decimalScale={0}
            display={
              <Text size="sm">
                {(doc.remedies?.fix_again ?? 1) === 0
                  ? "Off: a pull request that still has review findings after its fix rounds waits for you"
                  : `When review findings remain after a pull request's fix rounds, Muxxy runs another set on the complex tier, at most ${doc.remedies?.fix_again ?? 1} time${(doc.remedies?.fix_again ?? 1) === 1 ? "" : "s"}. Then the pull request waits for you.`}
              </Text>
            }
            changed={changed(s, ["remedies", "fix_again"])}
            reasons={s.reasons("fix_again")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["remedies", "fix_again"], v)}
          />,
          "How many more sets of fix rounds a pull request gets when review findings remain.",
        ],
        [
          "Raise a task's spend limit",
          <InlineField
            kind="number"
            label="Raise a task's spend limit"
            value={doc.remedies?.raise_limit ?? 1}
            min={0}
            max={3}
            decimalScale={0}
            display={
              <Text size="sm">
                {(doc.remedies?.raise_limit ?? 1) === 0
                  ? "Off: a task at its spend limit waits for you"
                  : `When a task reaches its spend limit, Muxxy raises the limit to what the task's next run needs, ${doc.remedies?.raise_limit ?? 1} time${(doc.remedies?.raise_limit ?? 1) === 1 ? "" : "s"}. Then the task waits for you. A raise is at most twice the limit and stays within the goal's budget. Muxxy never raises a goal's budget.`}
              </Text>
            }
            changed={changed(s, ["remedies", "raise_limit"])}
            reasons={s.reasons("raise_limit")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["remedies", "raise_limit"], v)}
          />,
          "How many times Muxxy raises the limit of a task that reaches it.",
        ],
        [
          "Split large issues",
          <InlineField
            kind="number"
            label="Split large issues"
            value={doc.remedies?.auto_split ?? 1}
            min={0}
            max={3}
            decimalScale={0}
            display={
              <Text size="sm">
                {(doc.remedies?.auto_split ?? 1) === 0
                  ? "Off: an issue too large for one pull request waits for you to split it or run it as one"
                  : `The planner splits an issue too large for one pull request into smaller issues, up to ${doc.remedies?.auto_split ?? 1} tr${(doc.remedies?.auto_split ?? 1) === 1 ? "y" : "ies"}. Then the issue waits for you.`}
              </Text>
            }
            changed={changed(s, ["remedies", "auto_split"])}
            reasons={s.reasons("auto_split")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["remedies", "auto_split"], v)}
          />,
          "How many times the planner splits an issue too large for one pull request.",
        ],
        [
          "Re-run failed checks",
          <InlineField
            kind="number"
            label="Re-run failed checks"
            value={doc.remedies?.rerun_checks ?? 1}
            min={0}
            max={3}
            decimalScale={0}
            display={
              <Text size="sm">
                {(doc.remedies?.rerun_checks ?? 1) === 0
                  ? "Off: a fix run starts as soon as a check fails"
                  : `Muxxy re-runs a pull request's failed GitHub Actions jobs ${doc.remedies?.rerun_checks ?? 1} time${(doc.remedies?.rerun_checks ?? 1) === 1 ? "" : "s"} before it starts a fix run. A job that failed by chance then costs no fix run.`}
              </Text>
            }
            changed={changed(s, ["remedies", "rerun_checks"])}
            reasons={s.reasons("rerun_checks")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["remedies", "rerun_checks"], v)}
          />,
          "How many times Muxxy re-runs failed checks before it starts a fix run.",
        ],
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
