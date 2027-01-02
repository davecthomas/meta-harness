import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { Badge, Button, Center, Group, List, Loader, Modal, Paper, Stack, Table, Tabs, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconArrowBackUp, IconCode, IconInfoCircle } from "@tabler/icons-react";
import { atLeast, Holds, useAccess } from "../../access";
import { api, ApiError, type ConfigKind, type ConfigSummary, type ConfigVersion } from "../../api";
import { CodeBlock } from "../../code/Code";
import { JSON_CODE } from "../../code/languages";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ReadOnlyNotice } from "../../components/ReadOnlyLabel";
import { SideScroll } from "../../components/SideScroll";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { DataTable, ErrorAlert, PageHeader, SectionTitle, usePageTitle } from "../../components/ui";
import { TaskPolicyView, type Staging } from "./ConfigViews";
import type { AdvancedServed, AsDeployment, SpendCeilings } from "./api";
import { AdvancedView } from "./AdvancedView";
import { PlanningView } from "./PlanningView";
import { SystemHealthView } from "./SystemHealthView";
import { OtherHarnessesView } from "./OtherHarnessesView";
import { MachinePricesView } from "./MachinePricesView";
import { TrustView } from "./TrustView";
import { ReposView } from "./ReposView";
import { ProfilesView } from "./ProfilesView";
import { SkillsView } from "./SkillsView";
import { JsonDialog, ReviewDialog, StagedBar } from "./StagedChanges";
import { AiModelsView, ModelWarnings } from "./AiModelsView";
import { useModelsDraft } from "./modelsDraft";
import { TrackersView } from "../trackers/TrackersView";
import { countChanges, reasonTarget, setIn, shapeProblems } from "./staging";
import type { Run } from "../../action";
import { useData } from "../../data";
import { keepTab, keptTab } from "./keptTab";
import { counted, dateTimeWithZone, number } from "../../display";
import { Notice } from "../../components/Notice";

const ORIGIN_COLORS: Record<string, string> = { seed: "gray", edit: "indigo", rollback: "orange" };
// What the first version of a kind is called. Muxxy writes it, from a file under config/ for some kinds and from
// other settings for others (the Advanced settings start from the task policy), so the label names neither, and the
// note stored with it is not shown.
export const FIRST_VERSION = "first version";

// Configuration: router tiers, harness profiles, the repo registry and the task policy. Each kind shows its active
// version laid out for reading, with every value edited in place. An edit stages; the staged changes are
// reviewed as a diff and saved together as one version (refused with every reason, each beside its value,
// when the service would refuse it). The version history makes any version active again.
export function ConfigPage() {
  usePageTitle("Configuration");
  const [params, setParams] = useSearchParams();
  const { data: config, error } = useData(api.configKinds());
  const kinds = config?.kinds ?? null;
  const source = config?.source ?? "db";
  const maxSandboxes = config?.max_sandboxes ?? null;
  const servers = config?.servers ?? 1;
  const ceilings = config?.spend_ceilings ?? null;
  const advanced = config?.advanced ?? null;
  const autoscale = config?.autoscale ?? false;
  // How many models the AI models tab offers to replace, which its tab shows.
  const toReplace = useData(kinds?.some((k) => k.kind === "ai_models") ? api.aiModels() : null).data?.state.offers.length ?? 0;
  // A `kind` in the address always wins: a link from Help, Needs you or an error opens its own tab. The router's
  // tiers are part of AI models now: an old link to them goes there.
  const asked = params.get("kind") as ConfigKind | null;
  // A link to one setting, which its tab scrolls to and opens: `/config?kind=advanced&field=<key>`.
  const field = params.get("field");
  const kind: ConfigKind | null = asked === "tiers" ? "ai_models" : asked;
  // The kinds with a tab, in the order the service lists them, which is the order a goal runs: a repo's settings
  // are on the Repos page, and the tiers are under AI models.
  const tabbed = (k: ConfigSummary) => k.kind !== "repos" && k.kind !== "tiers";
  // With no `kind`, the page opens on the tab this browser showed last. With none kept, or one the page no longer
  // offers, it opens on the first tab. The repositories' address shows no tab: it goes to the Repos page.
  const wanted = kind ?? (keptTab() as ConfigKind | null);
  const shown: ConfigKind | null = !kinds || kind === "repos" ? null : kinds.some((k) => tabbed(k) && k.kind === wanted) ? wanted : kinds.find(tabbed)?.kind ?? null;
  // Each tab that shows, from a click or a link, is the one the next visit to `/config` opens on.
  useEffect(() => {
    if (shown) keepTab(shown);
  }, [shown]);

  // The repositories' settings are on the Repos page, with everything else about a repo: the old address goes there.
  if (kind === "repos") return <Navigate to="/repos?tab=settings" replace />;
  if (!kinds) return error ? <><PageHeader title="Configuration" /><ErrorAlert error={error} /></> : <Center h={240}><Loader /></Center>;
  // `/config` alone becomes the address of the tab it opens on, in place of the visit. Back from a tab clicked next
  // then returns to this tab, where a bare `/config` would open the clicked tab again, since it is now the kept one.
  if (!asked && shown) {
    const next = new URLSearchParams(params);
    next.set("kind", shown);
    return <Navigate to={`/config?${next}`} replace />;
  }
  return (
    <>
      <PageHeader
        title="Configuration"
      />
      {source === "file" && (
        <Notice tone="warning" icon={<IconInfoCircle />} mb="lg" title="This deployment reads its configuration from files" action={{ none: "elsewhere" }}>
          Muxxy stores the versions you save here, but its services use them only once MH_CONFIG_SOURCE is db.
        </Notice>
      )}
      <Tabs value={shown} onChange={(value) => value && setParams({ kind: value })} keepMounted={false}>
        <SideScroll chosen={shown}>
          <Tabs.List mb="lg">
            {kinds.filter(tabbed).map((k) => (
              // The tab names the kind alone, so the row fits one line; its version is in the panel under it.
              <Tabs.Tab key={k.kind} value={k.kind} rightSection={k.kind === "ai_models" && toReplace > 0 && <ToReplace count={toReplace} />}>{k.title}</Tabs.Tab>
            ))}
          </Tabs.List>
        </SideScroll>
        {kinds.filter(tabbed).map((k) => (
          <Tabs.Panel key={k.kind} value={k.kind}>
            <KindPanel summary={k} maxSandboxes={maxSandboxes} servers={servers} autoscale={autoscale} ceilings={ceilings} advanced={advanced} field={k.kind === shown ? field : null} asDeployment={config?.as_deployment ?? null} />
          </Tabs.Panel>
        ))}
      </Tabs>
    </>
  );
}

// The mark beside the AI models tab's name: how many models it offers to replace.
function ToReplace({ count }: { count: number }) {
  const name = `${counted(count, "model")} to replace`;
  return <Badge size="sm" circle aria-label={name} title={name} data-testid="tab-models-to-replace">{number(count)}</Badge>;
}

// asDeployment: what a profile or a repo that leaves its own setting out gets (GET /v1/config `as_deployment`).
// autoscale: whether Muxxy adds and removes servers by itself, which sets the task policy's Task sandboxes at once.
// servers: how many servers run task sandboxes, which the task policy's line names.
export function KindPanel({ summary, maxSandboxes, servers, autoscale = false, ceilings, advanced, field, asDeployment }: { summary: ConfigSummary; maxSandboxes: number | null; servers?: number; autoscale?: boolean; ceilings?: SpendCeilings | null; advanced?: Record<string, AdvancedServed> | null; field?: string | null; asDeployment?: AsDeployment | null }) {
  const { data: current, error: currentError } = useData(api.config(summary.kind));
  const { data: versions, error: versionsError } = useData(api.configVersions(summary.kind));
  // The document with the staged changes, or null while nothing is staged.
  const [staged, setStaged] = useState<Record<string, any> | null>(null);
  const [reasons, setReasons] = useState<string[]>([]);
  const [reviewing, setReviewing] = useState(false);
  const [note, setNote] = useState("");
  // When the review was opened by the unsaved-changes prompt: answers it once the review saves or closes.
  const reviewDone = useRef<((saved: boolean) => void) | null>(null);
  // The error of the review's last save, when that save failed. Closing the review then answers the prompt with
  // it, so the prompt says what the save may have done, never that nothing was sent.
  const reviewFailed = useRef<unknown>(null);
  const [editingJson, setEditingJson] = useState(false);
  const [viewing, setViewing] = useState<ConfigVersion | null>(null);
  const profilesData = useData(["ai_models", "profiles", "skills"].includes(summary.kind) ? api.config("profiles") : null).data;
  const skillsData = useData(["profiles", "skills"].includes(summary.kind) ? api.config("skills") : null).data;
  const aiModels = summary.kind === "ai_models";
  const profileDocs = profilesData?.document.profiles ?? {};
  const profileNames = Object.keys(profileDocs);
  const skillNames = Object.keys(skillsData?.document.skills ?? {}).sort();
  // What the person may do with the kind, which is its own area of the access table (access.ts): a reader reads it,
  // and nothing on the panel changes it.
  const level = useAccess().level(summary.kind);
  const changes = atLeast(level, "change");
  // Default overage for a new goal, which the task policy's budget line names: the active Advanced document's value,
  // else the default the service serves. Read only from a service that has the Advanced settings; null until read.
  const advancedDoc = useData(summary.kind === "task_policy" && advanced?.default_overage_percent ? api.config("advanced") : null).data;
  const overage = advancedDoc ? (advancedDoc.document.default_overage_percent ?? advanced?.default_overage_percent?.default ?? null) : null;

  const original = current?.document ?? {};
  // AI models: the service checks each change to the draft, and says what the draft changes (modelsDraft.ts).
  const stageModels = useCallback((next: Record<string, any> | null) => {
    setStaged(next);
    setReasons([]);
    if (!next) setNote("");
  }, []);
  const models = useModelsDraft(aiModels && !!current, original, staged, stageModels, !changes);
  // Why the page's state could not be read, when it could not: the store reads it again.
  const modelsError = useData(aiModels ? api.aiModels() : null).error;
  const document = (aiModels ? models?.document : staged) ?? original;
  const count = !current ? 0 : aiModels ? (staged ? (models?.changes.length ?? 0) : 0) : countChanges(original, document);
  const dirty = aiModels ? !!staged : count > 0;

  // Stages a whole document; one that matches the active version leaves nothing staged.
  const replace = (next: Record<string, any>) => {
    if (models) return models.change(next);
    if (!countChanges(original, next)) return discard();
    // The refusal describes the document we sent, not the corrected draft.
    if (reasons.length && countChanges(document, next)) setReasons([]);
    setStaged(next);
  };

  function changed(saved: ConfigVersion, verb: string) {
    notifications.show({ color: "teal", title: `${summary.title} ${verb}`, message: `Version ${saved.version} is active.` });
  }

  // The checked save of every staged change, as one version, run by the review's Save button. A refusal with
  // reasons keeps the changes staged and the review open: the review lists the reasons, and each also shows
  // beside the value it is about. Any other failure shows beside the button, with what to do next.
  async function save(run: Run): Promise<void> {
    if (!current || !staged) return;
    setReasons([]);
    reviewFailed.current = null;
    let saved: ConfigVersion;
    try {
      saved = await run(api.saveConfig(summary.kind, aiModels ? document : staged, note));
    } catch (err) {
      reviewFailed.current = err;
      if (err instanceof ApiError && err.reasons.length) return setReasons(err.reasons);
      throw err;
    }
    unsaved.release();
    discard();
    changed(saved, "saved");
    closeReview(true);
  }

  function discard() {
    setStaged(null);
    setNote("");
    setReasons([]);
  }

  // Opens the review for the prompt's Save. Resolves true once a reviewed save succeeds. Closed with no save sent,
  // it resolves false, and the prompt says nothing was sent. Closed after a save that failed, it throws that
  // save's error, and the prompt says what the failure means.
  function review(): Promise<boolean> {
    reviewDone.current?.(false);
    reviewFailed.current = null;
    return new Promise<boolean>((resolve, reject) => {
      reviewDone.current = (saved) => {
        const failed = reviewFailed.current;
        if (!saved && failed) reject(failed);
        else resolve(saved);
      };
      openReview();
    });
  }

  function closeReview(saved: boolean) {
    setReviewing(false);
    const done = reviewDone.current;
    reviewDone.current = null;
    done?.(saved);
  }

  // Opening the review of AI models has the service check the draft again. It saves nothing.
  function openReview() {
    models?.check();
    setReviewing(true);
  }

  // Replace everywhere and Replace all. With a draft on the page, the swap is staged in it. With none, it is saved
  // at once as one version, unless it would add a warning: the answer is then the swapped draft with nothing saved,
  // and the review opens on it.
  async function swapModels(run: Run, swap: Record<string, string>): Promise<void> {
    if (!models) return;
    if (staged) return models.change(models.document, swap);
    const answer = await run(api.replaceModels(swap));
    if (answer.saved) return changed(answer, "saved");
    await models.change(answer.document);
    setReviewing(true);
  }

  // Saving from the prompt (leaving the page, or before a rollback) goes through the same review and note as
  // Review and save; the leave goes ahead only once that save succeeds.
  const unsaved = useUnsavedChanges({
    dirty,
    describe: `the ${KIND_NAMES[summary.kind]}, made on version ${current?.version ?? ""}`,
    save: review,
    saveOpensDialog: true,
    discard,
  });

  // Making another version active replaces the one the staged changes are based on, so staged changes are
  // saved or discarded first, through the same prompt as leaving the page. Keeping them makes nothing active.
  // Run by the version's Make active dialog, which stays open and busy until this ends.
  async function makeActive(run: Run, version: number): Promise<void> {
    const go = await new Promise<boolean>((resolve) => unsaved.confirm(() => resolve(true), () => resolve(false)));
    if (!go) return;
    const saved = await run(api.rollbackConfig(summary.kind, version));
    changed(saved, `rolled back to version ${version}`);
  }

  if (!current) return currentError || versionsError ? <ErrorAlert error={currentError ?? versionsError} /> : <Center h={160}><Loader /></Center>;
  const staging: Staging = {
    document,
    original,
    stage: (path, value) => replace(setIn(document, path, value)),
    reasons: (target) => reasons.filter((r) => reasonTarget(summary.kind, document, r) === target),
    // The service takes a change only from whoever changes the kind: everyone else reads it.
    readOnly: !changes,
  };
  const loose = reasons.filter((r) => reasonTarget(summary.kind, document, r) === null);
  // What the service says would stop a save of the AI models draft, which the review shows in place of Save.
  const problems = models && staged ? models.state.problems.map((problem) => problem.says) : undefined;

  // Inside, every shared control reads the kind's level (access.ts Holds): a reader gets no Make active and no field
  // that edits, and the page draws no Edit JSON and no Save.
  return (
    <Holds area={summary.kind}>
      <ReadOnlyNotice />
      {unsaved.element}
      <Paper mb="lg" p="md">
        <Group justify="space-between" wrap="wrap" gap="md">
          <Stack gap={2} style={{ flex: "1 1 360px" }}>
            <Text size="sm" data-testid="config-version-line">
              Active: Version {number(current.version)} · {current.origin === "seed" ? FIRST_VERSION : `saved by ${current.edited_by}`} · {dateTimeWithZone(current.created_at)}
              {current.note && current.origin !== "seed" ? ` · ${current.note}` : ""}
            </Text>
          </Stack>
          {changes && !dirty && <Button variant="default" leftSection={<IconCode size={16} />} onClick={() => setEditingJson(true)}>Edit JSON</Button>}
        </Group>
      </Paper>

      {changes && dirty && (
        <StagedBar count={count} version={current.version} onEdit={() => setEditingJson(true)} onDiscard={discard} onReview={openReview} />
      )}
      {loose.length > 0 && (
        // Only a save Muxxy refused leaves one, so whoever reads it can change the page.
        <Notice tone="error" mb="md" title="Not saved. Fix these problems, then save again." action={<Button size="xs" variant="default" leftSection={<IconCode size={14} />} onClick={() => setEditingJson(true)}>Edit JSON</Button>}>
          <List size="sm" spacing={4}>{loose.map((r) => <List.Item key={r}>{r}</List.Item>)}</List>
        </Notice>
      )}

      {aiModels && (models ? <AiModelsView draft={models} profiles={profileNames} replace={swapModels} /> : modelsError ? <ErrorAlert error={modelsError} /> : <Center h={160}><Loader /></Center>)}
      {summary.kind === "profiles" && <ProfilesView staging={staging} skills={skillNames} sandboxServices={asDeployment?.sandbox_services ?? null} />}
      {summary.kind === "skills" && <SkillsView staging={staging} profiles={profileDocs} />}
      {summary.kind === "repos" && <ReposView staging={staging} asDeployment={asDeployment?.repos ?? null} />}
      {summary.kind === "trackers" && <TrackersView staging={staging} />}
      {summary.kind === "planning" && <PlanningView staging={staging} />}
      {summary.kind === "task_policy" && <TaskPolicyView policy={document} maxSandboxes={maxSandboxes} servers={servers} autoscale={autoscale} staging={staging} ceilings={ceilings} overage={typeof overage === "number" ? overage : null} />}
      {summary.kind === "advanced" && <AdvancedView staging={staging} served={advanced} field={field} />}
      {summary.kind === "system_health" && <SystemHealthView staging={staging} />}
      {summary.kind === "other_harnesses" && <OtherHarnessesView staging={staging} />}
      {summary.kind === "machine_prices" && <MachinePricesView staging={staging} />}
      {summary.kind === "trust" && <TrustView staging={staging} />}

      <SectionTitle>Version history</SectionTitle>
      <DataTable head={["Version", "Change", "By", "When", "Note", ""]} minWidth={760}>
        {(versions ?? []).map((v) => (
          <Table.Tr key={v.version}>
            <Table.Td>
              <Group gap="xs">
                <Text fw={600} size="sm">v{v.version}</Text>
                {v.version === current.version && <Badge size="xs" color="teal" variant="dot">active</Badge>}
              </Group>
            </Table.Td>
            <Table.Td>
              <Badge size="sm" variant="light" color={ORIGIN_COLORS[v.origin]} tt="none">
                {v.origin === "rollback" ? `rollback to v${v.rolled_back_from}` : v.origin === "seed" ? FIRST_VERSION : v.origin}
              </Badge>
            </Table.Td>
            <Table.Td><Text size="sm">{v.edited_by}</Text></Table.Td>
            <Table.Td><Text size="sm" c="dimmed">{dateTimeWithZone(v.created_at)}</Text></Table.Td>
            <Table.Td><Text size="sm">{v.origin === "seed" ? "" : v.note}</Text></Table.Td>
            <Table.Td>
              <Group gap="xs" justify="flex-end" wrap="nowrap">
                <Button size="compact-sm" variant="subtle" onClick={() => setViewing(v)}>View</Button>
                {v.version !== current.version && (
                  <ConfirmButton
                    label="Make active"
                    title={`Make version ${v.version} active again?`}
                    says="Muxxy saves it as a new version, and the next task uses it."
                    cancel="Keep current"
                    size="compact-sm"
                    variant="default"
                    color="orange"
                    leftSection={<IconArrowBackUp size={14} />}
                    onConfirm={(run) => makeActive(run, v.version)}
                  />
                )}
              </Group>
            </Table.Td>
          </Table.Tr>
        ))}
      </DataTable>

      <Modal opened={viewing !== null} onClose={() => setViewing(null)} size="xl" title={viewing ? `${summary.title}, version ${viewing.version}` : ""}>
        {viewing && <CodeBlock style={{ maxHeight: "70vh", overflow: "auto" }} language={JSON_CODE} text={JSON.stringify(viewing.document, null, 2)} />}
      </Modal>
      {changes && reviewing && (
        <ReviewDialog
          version={current.version}
          before={original}
          after={document}
          note={note}
          onNote={setNote}
          onClose={() => closeReview(false)}
          reasons={reasons}
          onSave={save}
          changes={models?.changes}
          problems={problems}
          checking={models?.checking}
          notes={models && <ModelWarnings draft={models} onPick={() => closeReview(false)} />}
        />
      )}
      {changes && editingJson && (
        <JsonDialog title={dirty ? `${summary.title}: draft for version ${number(current.version + 1)}` : `${summary.title}: copy of active version ${number(current.version)}`} document={document}
          check={(d) => shapeProblems(summary.kind, d)} onClose={() => setEditingJson(false)} onApply={replace} />
      )}
    </Holds>
  );
}

// What each kind is called in a sentence.
const KIND_NAMES: Record<ConfigKind, string> = {
  ai_models: "AI models",
  tiers: "router tiers",
  trackers: "issue trackers",
  profiles: "harness profiles",
  repos: "repo registry",
  skills: "skills",
  planning: "planning",
  task_policy: "task policy",
  advanced: "Advanced settings",
  system_health: "System health settings",
  other_harnesses: "other harnesses",
  machine_prices: "machine prices",
  trust: "trust settings",
};

