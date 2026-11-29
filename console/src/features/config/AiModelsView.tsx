import { useEffect, useState, type ReactNode } from "react";
import { Badge, Button, Center, Code, Group, Loader, Stack, Table, Text } from "@mantine/core";
import { IconPencil } from "@tabler/icons-react";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import type { AiModelJob, AiModelsPage } from "./api";

// A model as `<engine>:<model>`; an engine alone runs its own default model.
function ModelName({ name }: { name: string }) {
  const [engine, ...rest] = name.split(":");
  const model = rest.join(":");
  return (
    <Group gap={6} wrap="nowrap">
      <Code>{model || engine}</Code>
      <Text size="xs" c="dimmed">{model ? engine : "its default model"}</Text>
    </Group>
  );
}

// A job's models, numbered from the one tried first.
function Tried({ models, profile }: { models: string[]; profile?: string }) {
  if (!models.length) return <Text size="sm" c="red">None set</Text>;
  return (
    <Stack gap={4}>
      {models.map((model, i) => (
        <Group key={`${i}-${model}`} gap="sm" wrap="nowrap" align="center">
          <Text size="sm" fw={600} w={18} ta="right">{i + 1}.</Text>
          <ModelName name={model} />
        </Group>
      ))}
      {profile && <Text size="xs" c="dimmed">Runs on the {profile} profile</Text>}
    </Stack>
  );
}

function pairs(candidates: unknown[]): { profile: string; models: string[] } {
  const split = candidates.map((c) => String(c).replace(/^harness:/, "").split("/", 2));
  const profiles = [...new Set(split.map(([profile]) => profile))];
  return { profile: profiles.join(", "), models: split.map(([, model]) => model ?? "") };
}

interface Row {
  key: string;
  name: string;
  does: string;
  models: ReactNode;
  edit: ReactNode;
}

// Every model Muxxy uses, one row for each job, with where each is changed today.
export function AiModelsView({ open }: { open: (kind: string) => void }) {
  const [page, setPage] = useState<AiModelsPage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.aiModels().then(setPage, (err) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  if (error) return <ErrorAlert error={error} />;
  if (!page) return <Center h={200}><Loader /></Center>;

  const editIn = (where: string) =>
    where === "file" ? (
      <Text size="xs" c="dimmed">config/planner.json</Text>
    ) : (
      <Button size="xs" variant="default" leftSection={<IconPencil size={14} />} onClick={() => open(where)}>
        Edit
      </Button>
    );

  const router = page.document.router ?? {};
  const classifier = router.classifier ?? {};
  const classifiers = [
    [classifier.engine, classifier.model].filter(Boolean).join(":"),
    ...((classifier.fallbacks ?? []) as { engine?: string; model?: string }[]).map((f) => [f.engine, f.model].filter(Boolean).join(":")),
  ].filter(Boolean);

  const rows: Row[] = [
    {
      key: "classify",
      name: "Choose a task's tier",
      does: "Reads a task and says how hard it is",
      models: <Tried models={classifiers} />,
      edit: editIn("tiers"),
    },
    ...((router.tiers ?? []) as { name: string; models?: unknown[] }[]).map((tier) => {
      const { profile, models } = pairs(tier.models ?? []);
      return {
        key: `code-${tier.name}`,
        name: `Write code, ${tier.name} tier`,
        does: tier.name === router.default_tier ? "Does a task's work. The tier a task gets when no classifier answers" : "Does a task's work",
        models: <Tried models={models} profile={profile} />,
        edit: editIn("tiers"),
      };
    }),
    ...page.jobs.map((job: AiModelJob) => {
      const doc = page.document.jobs[job.key] ?? { models: [] };
      const differ = new Set((doc.set_by ?? []).map((s) => s.model).filter(Boolean)).size > 1;
      return {
        key: job.key,
        name: job.name,
        does: job.does,
        models: (
          <Stack gap={6}>
            <Tried models={doc.models} profile={doc.profile} />
            {!job.fallback && <Badge variant="light" color="gray" w="fit-content">No fallback: two embedding models' numbers cannot be compared</Badge>}
            {differ && (
              <Stack gap={2} data-testid={`differ-${job.key}`}>
                <Text size="xs" c="orange">These settings name different models today:</Text>
                {(doc.set_by ?? []).map((s) => (
                  <Text key={s.setting} size="xs" c="dimmed">{s.setting}: {s.model || "none"}</Text>
                ))}
              </Stack>
            )}
          </Stack>
        ),
        edit: editIn(job.edited_in),
      };
    }),
  ];

  return (
    <Table.ScrollContainer minWidth={720} type="native">
      <Table withTableBorder verticalSpacing="sm" data-testid="ai-models">
        <Table.Thead>
          <Table.Tr>
            <Table.Th w="30%">Job</Table.Th>
            <Table.Th>Models, in the order tried</Table.Th>
            <Table.Th w={150}>Changed in</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {rows.map((row) => (
            <Table.Tr key={row.key} data-testid={`job-${row.key}`}>
              <Table.Td>
                <Text fw={600} size="sm">{row.name}</Text>
                <Text size="xs" c="dimmed">{row.does}</Text>
              </Table.Td>
              <Table.Td>{row.models}</Table.Td>
              <Table.Td>{row.edit}</Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}
