import { useState } from "react";
import { ActionIcon, Badge, Button, Group, Stack, Table, Text, TextInput, Tooltip } from "@mantine/core";
import { IconPlus, IconTrash } from "@tabler/icons-react";
import { api } from "../../api";
import { InlineField } from "../../components/InlineField";
import { PickedName, Unreadable } from "../../components/PickedName";
import { DataTable } from "../../components/ui";
import { changed, ownChoices, Reasons, stageOptional, type OwnSetting, type Staging } from "./ConfigViews";
import { RemovedRows, removedEntries } from "./RemovedRows";
import { useData } from "../../data";

// Each column's name and what it decides.
export const PROFILE_HEAD: [label: string, info: string][] = [
  ["Profile", "The name a task uses to pick these settings."],
  ["Tools", "The tools a run on this profile may call."],
  ["Skills", "The skills a run on this profile can load."],
  ["Limits", "How many turns and minutes a run may take."],
  ["Resources", "The processors and memory a run's sandbox gets."],
  ["Bash allowlist", "The programs a run may start from the shell."],
  ["Image", "The sandbox image a run starts from."],
  ["Database", "Whether a run gets its own Postgres database beside it. As the deployment follows Database beside every run on Advanced."],
  ["", ""],
];

// Database beside a profile's runs, as sandbox.services_for reads `services`: a list naming postgres is on, any
// other list is off, and none leaves it to Database beside every run on Advanced.
function databaseOf(profile: Record<string, any>): OwnSetting {
  if (!Array.isArray(profile.services)) return "deployment";
  return profile.services.includes("postgres") ? "on" : "off";
}

// What a profile added from the table starts as: the lean profile's tools and limits, the default image.
const NEW_PROFILE = { image: null, tools: ["read", "write", "edit", "ls", "find", "grep", "bash"], max_turns: 80, max_minutes: 45 };

// The harness images the deployment builds, which a profile's image is picked from: known is null while they
// load, and error says why they could not be listed. fallback: the image a profile with no image runs.
function useImages() {
  const read = useData(api.configImages());
  return {
    known: read.data?.images.map((image) => image.name) ?? null,
    fallback: read.data?.default ?? null,
    error: read.error,
  };
}

// The programs one harness image has: known is null while they load, and error says why they could not be
// listed. image: the name they were listed under, the default image's own name when the profile names none.
type ProgramList = { image: string | null; known: string[] | null; error: string | null };

// The programs of each image the profiles run, by the profile's image ("" for the default), each read once. A
// read-only view reads none: only an edit picks from them.
function ProgramField({ s, name, value, image }: { s: Staging; name: string; value: string[]; image: string }) {
  const read = useData(s.readOnly ? null : api.configImagePrograms(image || undefined));
  const list: ProgramList = { image: read.data?.image ?? (image || null), known: read.data?.programs ?? null, error: read.error };
  return <AllowlistField s={s} name={name} value={value} list={list} />;
}

// The list's own spelling of a program: the exact name first, else one that differs only in capitals.
function onList(known: string[], name: string): string | undefined {
  return known.find((k) => k === name) ?? known.find((k) => k.toLowerCase() === name.toLowerCase());
}

// A profile's bash allowlist. The field offers the programs its image has, in the list's own spelling, and
// takes a typed name the list lacks: a repo installs tools of its own when a task starts (pytest, ruff, tsc),
// and the image has none of them. Such a name was once refused and marked in orange under every profile, a
// warning with nothing to act on. While the list loads, or when it cannot be read (the field says why), names
// are typed.
function AllowlistField({ s, name, value, list }: { s: Staging; name: string; value: string[]; list: ProgramList }) {
  const at = ["profiles", name, "bash_allow"];
  const known = list.known?.length ? list.known : null;
  const commit = (next: string[]) => {
    if (!known) return stageOptional(s, at, next);
    stageOptional(s, at, Array.from(new Set(next.map((p) => onList(known, p) ?? p.trim()).filter(Boolean))));
  };
  return (
    <Stack gap={2}>
      <InlineField
        kind="tags"
        label={`Bash allowlist of ${name}`}
        value={value}
        data={known ?? []}
        monospace
        empty="any program"
        placeholder={known ? "Pick or type a program, Enter to add; Enter again to save" : list.error ? "Type each program's exact name" : undefined}
        display={
          value.length ? (
            <Tooltip multiline w={320} label={value.join(", ")}>
              <Badge variant="outline" tt="none">{value.length} programs</Badge>
            </Tooltip>
          ) : undefined
        }
        changed={changed(s, at)}
        reasons={s.reasons(`profile:${name}:bash_allow`)}
        readOnly={s.readOnly}
        onCommit={commit}
      />
      <Unreadable what={list.image ? `programs of ${list.image}` : "programs of the default image"} error={list.error} />
    </Stack>
  );
}

// The harness profiles, one row each: tools, limits, resources, bash allowlist and image, each edited in place.
// skills: every skill a profile may name, from the skills configuration. A profile's image is picked from the
// images the deployment builds, since a run on an image that does not exist fails at start; empty is the default.
// sandboxServices: Database beside every run on Advanced, what a profile that leaves `services` out gets; null when
// it could not be read.
export function ProfilesView({ staging: s, skills = [], sandboxServices = null }: { staging: Staging; skills?: string[]; sandboxServices?: boolean | null }) {
  const profiles: Record<string, any> = s.document.profiles ?? {};
  const images = useImages();
  // The tools a profile may name, as the save checks them; a tool is typed until they load. A read-only view reads
  // none: only an edit picks from them.
  const tools = useData(s.readOnly ? null : api.configTools()).data?.tools ?? [];
  // Resources are both or neither: a value emptied drops it, and resources left empty are dropped.
  const stageResource = (name: string, key: string, value: number | null) => {
    const next = { ...(profiles[name].resources ?? {}) };
    if (value === null) delete next[key];
    else next[key] = value;
    s.stage(["profiles", name, "resources"], Object.keys(next).length ? next : undefined);
  };
  return (
    <>
    <DataTable head={PROFILE_HEAD} minWidth={1120}>
      {Object.entries(profiles).map(([name, p]) => {
        const at = (...keys: string[]) => ["profiles", name, ...keys];
        return (
          <Table.Tr key={name} data-testid={`profile-${name}`}>
            <Table.Td>
              <Group gap={6} wrap="nowrap">
                <Text fw={600} size="sm">{name}</Text>
                {s.original.profiles?.[name] === undefined && <Badge size="xs" color="yellow" variant="light" tt="none">not saved</Badge>}
              </Group>
              <Reasons reasons={s.reasons(`profile:${name}`)} />
            </Table.Td>
            <Table.Td maw={260}>
              <InlineField kind="tags" label={`Tools of ${name}`} value={p.tools ?? []} data={tools} changed={changed(s, at("tools"))} reasons={s.reasons(`profile:${name}:tools`)} readOnly={s.readOnly} onCommit={(v) => s.stage(at("tools"), v)} />
            </Table.Td>
            <Table.Td maw={220}>
              <InlineField
                kind="tags"
                label={`Skills of ${name}`}
                value={p.skills ?? []}
                data={skills}
                empty="none"
                changed={changed(s, at("skills"))}
                reasons={s.reasons(`profile:${name}:skills`)}
                readOnly={s.readOnly}
                onCommit={(v) => stageOptional(s, at("skills"), v)}
              />
            </Table.Td>
            <Table.Td>
              <Stack gap={2}>
                <InlineField kind="number" label={`Max turns of ${name}`} value={p.max_turns ?? null} min={1} decimalScale={0} suffix=" turns" changed={changed(s, at("max_turns"))} reasons={s.reasons(`profile:${name}:max_turns`)} readOnly={s.readOnly} onCommit={(v) => s.stage(at("max_turns"), v)} />
                <InlineField kind="number" label={`Max minutes of ${name}`} value={p.max_minutes ?? null} min={1} suffix=" min" changed={changed(s, at("max_minutes"))} reasons={s.reasons(`profile:${name}:max_minutes`)} readOnly={s.readOnly} onCommit={(v) => s.stage(at("max_minutes"), v)} />
              </Stack>
            </Table.Td>
            <Table.Td>
              <Stack gap={2}>
                <InlineField kind="number" label={`vCPU of ${name}`} value={p.resources?.cpu ?? null} min={0.5} step={0.5} decimalScale={1} allowEmpty suffix=" vCPU" empty="default vCPU" changed={changed(s, at("resources", "cpu"))} reasons={s.reasons(`profile:${name}:resources.cpu`)} readOnly={s.readOnly} onCommit={(v) => stageResource(name, "cpu", v)} />
                <InlineField kind="number" label={`Memory of ${name}`} value={p.resources?.memory_gb ?? null} min={1} allowEmpty suffix=" GB" empty="default memory" changed={changed(s, at("resources", "memory_gb"))} reasons={s.reasons(`profile:${name}:resources.memory_gb`)} readOnly={s.readOnly} onCommit={(v) => stageResource(name, "memory_gb", v)} />
              </Stack>
            </Table.Td>
            <Table.Td maw={260}>
              <ProgramField s={s} name={name} value={p.bash_allow ?? []} image={p.image ?? ""} />
            </Table.Td>
            <Table.Td>
              <PickedName
                label={`Image of ${name}`}
                what="image"
                where="The deployment"
                value={p.image ?? ""}
                empty={images.fallback ? `default (${images.fallback})` : "default"}
                known={images.known}
                unreadable={images.error}
                testId={`image-unknown-${name}`}
                changed={changed(s, at("image"))}
                readOnly={s.readOnly}
                onCommit={(v) => s.stage(at("image"), v || null)}
              />
              <Reasons reasons={s.reasons(`profile:${name}:image`)} />
            </Table.Td>
            <Table.Td>
              <InlineField
                kind="select"
                label={`Database of ${name}`}
                value={databaseOf(p)}
                data={ownChoices(sandboxServices)}
                changed={changed(s, at("services"))}
                reasons={s.reasons(`profile:${name}:services`)}
                readOnly={s.readOnly}
                onCommit={(v) => s.stage(at("services"), v === "on" ? ["postgres"] : v === "off" ? [] : undefined)}
              />
            </Table.Td>
            <Table.Td>
              {!s.readOnly && (
                <ActionIcon variant="subtle" color="red" aria-label={`Remove profile ${name}`} onClick={() => s.stage(["profiles", name], undefined)}>
                  <IconTrash size={16} />
                </ActionIcon>
              )}
            </Table.Td>
          </Table.Tr>
        );
      })}
      {!s.readOnly && <AddProfileRow names={Object.keys(profiles)} onAdd={(name) => s.stage(["profiles", name], NEW_PROFILE)} />}
    </DataTable>
    <Unreadable what="harness images" error={images.error} />
    {!s.readOnly && <RemovedRows what="profile" rows={removedEntries(s, "profiles")} />}
    </>
  );
}

function AddProfileRow({ names, onAdd }: { names: string[]; onAdd: (name: string) => void }) {
  const [name, setName] = useState("");
  const trimmed = name.trim();
  const why = !trimmed ? null : names.includes(trimmed) ? "Another profile already has that name" : /\s|\//.test(trimmed) ? "A name can't contain spaces or slashes" : null;
  const add = () => {
    if (!trimmed || why) return;
    onAdd(trimmed);
    setName("");
  };
  return (
    <Table.Tr>
      <Table.Td colSpan={PROFILE_HEAD.length}>
        <Group gap="xs" align="flex-start">
          <TextInput
            size="xs"
            aria-label="New profile name"
            placeholder="New profile name"
            value={name}
            error={why}
            onChange={(e) => setName(e.currentTarget.value)}
            onKeyDown={(e) => e.key === "Enter" && add()}
          />
          <Button size="xs" variant="light" leftSection={<IconPlus size={14} />} disabled={!trimmed || why !== null} onClick={add}>
            Add profile
          </Button>
        </Group>
      </Table.Td>
    </Table.Tr>
  );
}
