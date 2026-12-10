import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { Alert, Badge, Button, Center, Code, Group, List, Loader, Modal, Paper, Popover, Stack, Table, Tabs, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconArrowBackUp, IconCode, IconInfoCircle } from "@tabler/icons-react";
import { errorText } from "../../components/ReadFailed";
import { api, ApiError, type ConfigKind, type ConfigSummary, type ConfigVersion } from "../../api";
import { useAdmin } from "../../components/Role";
import { SideScroll } from "../../components/SideScroll";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { DataTable, ErrorAlert, PageHeader, SectionTitle, when, usePageTitle } from "../../components/ui";
import { TaskPolicyView, type Staging } from "./ConfigViews";
import { PlanningView } from "./PlanningView";
import { SystemHealthView } from "./SystemHealthView";
import { OtherHarnessesView } from "./OtherHarnessesView";
import { MachinePricesView } from "./MachinePricesView";
import { ReposView } from "./ReposView";
import { ProfilesView } from "./ProfilesView";
import { SkillsView } from "./SkillsView";
import { JsonDialog, ReviewDialog, StagedBar } from "./StagedChanges";
import { AiModelsView } from "./AiModelsView";
import { useClassifierEngines } from "./ClassifierFields";
import { TrackersView } from "../trackers/TrackersView";
import { countChanges, reasonTarget, setIn, shapeProblems } from "./staging";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

const ORIGIN_COLORS: Record<string, string> = { seed: "gray", edit: "indigo", rollback: "orange" };

// Configuration: router tiers, harness profiles, the repo registry and the task policy. Each kind shows its active
// version laid out for reading, with every value edited in place. An edit stages; the staged changes are
// reviewed as a diff and saved together as one version (refused with every reason, each beside its value,
// when the service would refuse it). The version history makes any version active again.
export function ConfigPage() {
  usePageTitle("Configuration");
  const [params, setParams] = useSearchParams();
  const [kinds, setKinds] = useState<ConfigSummary[] | null>(null);
  const [source, setSource] = useState<"db" | "file">("db");
  const [maxSandboxes, setMaxSandboxes] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The page opens on AI models. The router's tiers are part of it now: an old link to them goes there.
  const asked = (params.get("kind") as ConfigKind) || "ai_models";
  const kind: ConfigKind = asked === "tiers" ? "ai_models" : asked;
  // The kinds with a tab: a repo's settings are on the Repos page, and the tiers are under AI models.
  const tabbed = (k: ConfigSummary) => k.kind !== "repos" && k.kind !== "tiers";

  const reload = useCallback(() => {
    notMoved(api.configKinds()).then(
      (r) => {
        setKinds(r.kinds);
        setSource(r.source);
        setMaxSandboxes(r.max_sandboxes ?? null);
      },
      (err) => setError(errorText(err)),
    );
  }, []);

  useEffect(reload, [reload]);

  // The repositories' settings are on the Repos page, with everything else about a repo: the old address goes there.
  if (kind === "repos") return <Navigate to="/repos?tab=settings" replace />;
  if (!kinds) return error ? <><PageHeader title="Configuration" /><ErrorAlert error={error} /></> : <Center h={240}><Loader /></Center>;
  const shown = kinds.some((k) => tabbed(k) && k.kind === kind) ? kind : kinds.find(tabbed)?.kind ?? null;
  return (
    <>
      <PageHeader
        title="Configuration"
      />
      {source === "file" && (
        <Alert color="yellow" icon={<IconInfoCircle />} mb="lg" title="This deployment reads its configuration from files">
          Muxxy stores the versions you save here, but its services use them only once MH_CONFIG_SOURCE is db.
        </Alert>
      )}
      <Tabs value={shown} onChange={(value) => value && setParams({ kind: value })} keepMounted={false}>
        <SideScroll chosen={shown}>
          <Tabs.List mb="lg">
            {kinds.filter(tabbed).map((k) => (
              // The tab names the kind alone, so the row fits one line; its version is in the panel under it.
              <Tabs.Tab key={k.kind} value={k.kind}>{k.title}</Tabs.Tab>
            ))}
          </Tabs.List>
        </SideScroll>
        {kinds.filter(tabbed).map((k) => (
          <Tabs.Panel key={k.kind} value={k.kind}>
            <KindPanel summary={k} onSaved={reload} maxSandboxes={maxSandboxes} />
          </Tabs.Panel>
        ))}
      </Tabs>
    </>
  );
}

export function KindPanel({ summary, onSaved, maxSandboxes }: { summary: ConfigSummary; onSaved: () => void; maxSandboxes: number | null }) {
  const [current, setCurrent] = useState<ConfigVersion | null>(null);
  const [versions, setVersions] = useState<ConfigVersion[]>([]);
  // The document with the staged changes, or null while nothing is staged.
  const [staged, setStaged] = useState<Record<string, any> | null>(null);
  const [reasons, setReasons] = useState<string[]>([]);
  const [reviewing, setReviewing] = useState(false);
  // When the review was opened by the unsaved-changes prompt: answers it once the review saves or closes.
  const reviewDone = useRef<((saved: boolean) => void) | null>(null);
  const [editingJson, setEditingJson] = useState(false);
  const [viewing, setViewing] = useState<ConfigVersion | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [profileNames, setProfileNames] = useState<string[]>([]);
  // The profiles, for which skills each names; and the skills, for the profiles' choices.
  const [profileDocs, setProfileDocs] = useState<Record<string, { skills?: string[]; tools?: string[] }>>({});
  const [skillNames, setSkillNames] = useState<string[]>([]);
  const [models, setModels] = useState<string[]>([]);
  const classifiers = useClassifierEngines(summary.kind === "ai_models");
  const admin = useAdmin();

  const load = useCallback(async () => {
    try {
      const [active, history] = await Promise.all([notMoved(api.config(summary.kind)), notMoved(api.configVersions(summary.kind))]);
      setCurrent(active);
      setVersions(history);
    } catch (err) {
      setError(errorText(err));
    }
  }, [summary.kind]);

  useEffect(() => {
    void load();
  }, [load]);

  // What one kind's view offers from another: a tier candidate names a harness profile and a model, a profile
  // names skills, and a skill says which profiles use it.
  useEffect(() => {
    // The task policy picks its reviewers, and planning its planner, from the same profiles and models.
    if (!["ai_models", "profiles", "skills"].includes(summary.kind)) return;
    notMoved(api.config("profiles")).then(
      (p) => {
        setProfileNames(Object.keys(p.document.profiles ?? {}));
        setProfileDocs(p.document.profiles ?? {});
      },
      () => setProfileNames([]),
    );
    notMoved(api.config("skills")).then((k) => setSkillNames(Object.keys(k.document.skills ?? {}).sort()), () => setSkillNames([]));
    notMoved(api.configModels()).then((m) => setModels(m.map((x) => x.name)), () => setModels([]));
  }, [summary.kind]);

  const original = current?.document ?? {};
  const document = staged ?? original;
  const count = current ? countChanges(original, document) : 0;

  // Stages a whole document; one that matches the active version leaves nothing staged.
  const replace = (next: Record<string, any>) => setStaged(countChanges(original, next) ? next : null);

  async function changed(saved: ConfigVersion, verb: string) {
    notifications.show({ color: "teal", title: `${summary.title} ${verb}`, message: `Version ${saved.version} is active.` });
    await load();
    onSaved();
  }

  // The checked save of every staged change, as one version. A refusal keeps the changes staged and shows
  // each reason beside the value it is about.
  async function save(note: string): Promise<boolean> {
    if (!current || !staged) return false;
    setReasons([]);
    setError(null);
    try {
      const saved = await notMovedSend(api.saveConfig(summary.kind, staged, note));
      unsaved.release();
      setStaged(null);
      await changed(saved, "saved");
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.reasons.length) setReasons(err.reasons);
      else setError(errorText(err));
      return false;
    }
  }

  function discard() {
    setStaged(null);
    setReasons([]);
  }

  // Opens the review; resolves true once a reviewed save succeeds, false when it is refused or closed.
  function review(): Promise<boolean> {
    reviewDone.current?.(false);
    return new Promise<boolean>((resolve) => {
      reviewDone.current = resolve;
      setReviewing(true);
    });
  }

  function closeReview(saved: boolean) {
    setReviewing(false);
    const done = reviewDone.current;
    reviewDone.current = null;
    done?.(saved);
  }

  // Saving from the prompt (leaving the page, or before a rollback) goes through the same review and note as
  // Review and save; the leave goes ahead only once that save succeeds.
  const unsaved = useUnsavedChanges({
    dirty: count > 0,
    describe: `the ${KIND_NAMES[summary.kind]}, made on version ${current?.version ?? ""}`,
    save: review,
    saveOpensDialog: true,
    discard,
  });

  // Making another version active replaces the one the staged changes are based on, so staged changes are
  // saved or discarded first, through the same prompt as leaving the page.
  function rollback(version: number) {
    unsaved.confirm(() => void makeActive(version));
  }

  async function makeActive(version: number) {
    try {
      await changed(await notMovedSend(api.rollbackConfig(summary.kind, version)), `rolled back to version ${version}`);
    } catch (err) {
      const why = err instanceof ApiError && err.reasons.length ? err.reasons : null;
      notifications.show({
        color: "red",
        title: `Muxxy could not make version ${version} active`,
        message: why ? why.join("; ") : errorText(err),
        autoClose: false,
      });
    }
  }

  if (!current) return error ? <ErrorAlert error={error} /> : <Center h={160}><Loader /></Center>;
  const staging: Staging = {
    document,
    original,
    stage: (path, value) => replace(setIn(document, path, value)),
    reasons: (target) => reasons.filter((r) => reasonTarget(summary.kind, document, r) === target),
    // The service takes a change only from an admin: everyone else reads the configuration.
    readOnly: !admin,
  };
  const loose = reasons.filter((r) => reasonTarget(summary.kind, document, r) === null);

  return (
    <>
      {unsaved.element}
      <Paper mb="lg" p="md">
        <Group justify="space-between" wrap="wrap" gap="md">
          <Stack gap={2} style={{ flex: "1 1 360px" }}>
            <Text size="sm" className="mh-wrap-phone" data-testid="config-version-line">
              Version {current.version} · {current.origin === "seed" ? "from the deployment's file" : `saved by ${current.edited_by}`} · {when(current.created_at)}
              {current.note && current.origin !== "seed" ? ` · ${current.note}` : ""}
            </Text>
          </Stack>
          {admin ? (
            <Button variant="default" leftSection={<IconCode size={16} />} onClick={() => setEditingJson(true)}>Advanced: JSON</Button>
          ) : (
            <Badge variant="light" color="gray" tt="none" data-testid="read-only">Only an admin can change this</Badge>
          )}
        </Group>
      </Paper>

      {count > 0 && (
        <StagedBar count={count} version={current.version} onDiscard={discard} onReview={() => setReviewing(true)} />
      )}
      {loose.length > 0 && (
        <Alert color="red" mb="md" title="Not saved. Fix these problems, then save again.">
          <List size="sm" spacing={4}>{loose.map((r) => <List.Item key={r}>{r}</List.Item>)}</List>
        </Alert>
      )}
      <ErrorAlert error={error} />

      {summary.kind === "ai_models" && (
        <AiModelsView
          staging={staging}
          profileTools={Object.fromEntries(profileNames.map((name) => [name, profileDocs[name]?.tools ?? []]))}
          models={models}
          classifiers={classifiers}
        />
      )}
      {summary.kind === "profiles" && <ProfilesView staging={staging} skills={skillNames} />}
      {summary.kind === "skills" && <SkillsView staging={staging} profiles={profileDocs} />}
      {summary.kind === "repos" && <ReposView staging={staging} />}
      {summary.kind === "trackers" && <TrackersView staging={staging} />}
      {summary.kind === "planning" && <PlanningView staging={staging} />}
      {summary.kind === "task_policy" && <TaskPolicyView policy={document} maxSandboxes={maxSandboxes} staging={staging} />}
      {summary.kind === "system_health" && <SystemHealthView staging={staging} />}
      {summary.kind === "other_harnesses" && <OtherHarnessesView staging={staging} />}
      {summary.kind === "machine_prices" && <MachinePricesView staging={staging} />}

      <SectionTitle>Version history</SectionTitle>
      <DataTable head={["Version", "Change", "By", "When", "Note", ""]} minWidth={760}>
        {versions.map((v) => (
          <Table.Tr key={v.version}>
            <Table.Td>
              <Group gap="xs">
                <Text fw={600} size="sm">v{v.version}</Text>
                {v.version === current.version && <Badge size="xs" color="teal" variant="light">active</Badge>}
              </Group>
            </Table.Td>
            <Table.Td>
              <Badge size="sm" variant="light" color={ORIGIN_COLORS[v.origin]} tt="none">
                {v.origin === "rollback" ? `rollback to v${v.rolled_back_from}` : v.origin === "seed" ? "from the deployment's file" : v.origin}
              </Badge>
            </Table.Td>
            <Table.Td><Text size="sm">{v.edited_by}</Text></Table.Td>
            <Table.Td><Text size="sm" c="dimmed">{when(v.created_at)}</Text></Table.Td>
            <Table.Td><Text size="sm">{v.note}</Text></Table.Td>
            <Table.Td>
              <Group gap="xs" justify="flex-end" wrap="nowrap">
                <Button size="compact-sm" variant="subtle" onClick={() => setViewing(v)}>View</Button>
                {v.version !== current.version && <RollbackButton version={v.version} onConfirm={() => rollback(v.version)} />}
              </Group>
            </Table.Td>
          </Table.Tr>
        ))}
      </DataTable>

      <Modal opened={viewing !== null} onClose={() => setViewing(null)} size="xl" title={viewing ? `${summary.title}, version ${viewing.version}` : ""}>
        {viewing && <Code block style={{ maxHeight: "70vh", overflow: "auto" }}>{JSON.stringify(viewing.document, null, 2)}</Code>}
      </Modal>
      {reviewing && (
        <ReviewDialog
          version={current.version}
          before={original}
          after={document}
          onClose={() => closeReview(false)}
          reasons={reasons}
          onSave={async (note) => {
            const ok = await save(note);
            // A refused save keeps the review open, with why: the reasons are also beside their values behind it.
            if (ok) closeReview(true);
            return ok;
          }}
        />
      )}
      {editingJson && (
        <JsonDialog title={`${summary.title}: version ${current.version}${count ? ` with ${count} unsaved ${count === 1 ? "change" : "changes"}` : ""}`} document={document} check={(d) => shapeProblems(summary.kind, d)} onClose={() => setEditingJson(false)} onApply={replace} />
      )}
    </>
  );
}

function RollbackButton({ version, onConfirm }: { version: number; onConfirm: () => void }) {
  const [opened, setOpened] = useState(false);
  return (
    <Popover opened={opened} onChange={setOpened} position="bottom-end" withArrow shadow="md">
      <Popover.Target>
        <Button size="compact-sm" variant="light" color="orange" leftSection={<IconArrowBackUp size={14} />} onClick={() => setOpened((o) => !o)}>
          Make active
        </Button>
      </Popover.Target>
      <Popover.Dropdown maw={300}>
        <Text size="sm" mb="sm">Make version {version} active again? Muxxy saves it as a new version, and the next task uses it.</Text>
        <Group justify="flex-end" gap="xs">
          <Button size="xs" variant="default" onClick={() => setOpened(false)}>Keep current</Button>
          <Button size="xs" color="orange" onClick={() => { setOpened(false); onConfirm(); }}>Make active</Button>
        </Group>
      </Popover.Dropdown>
    </Popover>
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
  system_health: "System health settings",
  other_harnesses: "other harnesses",
  machine_prices: "machine prices",
};

