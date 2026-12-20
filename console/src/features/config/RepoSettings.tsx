import { ActionIcon, Button, Group, Stack, TagsInput, Text } from "@mantine/core";
import { IconPlus, IconTrash } from "@tabler/icons-react";
import { InlineField, type DraftProps } from "../../components/InlineField";
import { LabelInput, NO_LABEL } from "./AdvancedView";
import type { RepoAsDeployment } from "./api";
import { changed, ownChoices, type OwnSetting, type Staging } from "./ConfigViews";

// A repo's own File headers and theme labels, kept in its entry of the repos document as `file_headers`, `themes`
// and `default_theme`. An entry that leaves them out gets the deployment's: its entry in config/provenance.json, else
// File headers on Advanced; and its themes in config/theme_labels.json (planner/repos.py). Leaving them out stores
// nothing, and the deployment's are never copied in.

type Theme = { label: string; paths: string[] };
// What the themes editor edits: the repo's themes and the label of work no theme covers ("" for none). deployment:
// the repo has none of its own, so the deployment's apply.
type Themes = { themes: Theme[]; default_theme: string; deployment: boolean };

// The entry with its own settings changed, staged as one value, since two stages in one commit would each start
// from the same document.
function stageEntry(s: Staging, name: string, changes: Record<string, unknown>) {
  const entry: Record<string, unknown> = { ...(s.document.repos?.[name] ?? {}), ...changes };
  for (const key of Object.keys(changes)) if (changes[key] === undefined) delete entry[key];
  s.stage(["repos", name], entry);
}

// File headers on the files a run creates in this repo: on, off, or the deployment's.
export function FileHeadersField({ s, name, entry, deployment }: { s: Staging; name: string; entry: Record<string, any>; deployment?: RepoAsDeployment }) {
  const own: OwnSetting = entry.file_headers === true ? "on" : entry.file_headers === false ? "off" : "deployment";
  return (
    <InlineField
      kind="select"
      label={`File headers of ${name}`}
      value={own}
      data={ownChoices(deployment?.file_headers)}
      changed={changed(s, ["repos", name, "file_headers"])}
      reasons={s.reasons(`repo:${name}:file_headers`)}
      readOnly={s.readOnly}
      onCommit={(v) => stageEntry(s, name, { file_headers: v === "on" ? true : v === "off" ? false : undefined })}
    />
  );
}

function themesOf(entry: Record<string, any>, deployment?: RepoAsDeployment): Themes {
  if (Array.isArray(entry.themes)) {
    return { themes: entry.themes, default_theme: typeof entry.default_theme === "string" ? entry.default_theme : "", deployment: false };
  }
  return { themes: deployment?.themes ?? [], default_theme: deployment?.default_theme ?? "", deployment: true };
}

const sameThemes = (a: Themes, b: Themes) => JSON.stringify(a) === JSON.stringify(b);

// Why the draft cannot be staged. The service checks the rest when the change is saved: one label each, and no path
// in two themes.
function themesProblem(draft: Themes): string | null {
  if (draft.deployment) return null;
  if (draft.themes.some((t) => !t.label.trim() || !t.paths.length)) return "Give each theme a label and at least one path, or remove it.";
  if (!draft.themes.length && draft.default_theme) return "The label of other work needs at least one theme. Add a theme, or remove the label.";
  return null;
}

// The labels the planner gives this repo's new issues by the paths they change: each theme a label and the paths it
// covers (the longest path holding a file decides), and the label of work no theme covers. While the repo has none of
// its own, the editor starts from the deployment's, and a save that changes nothing copies nothing in.
export function ThemesField({ s, name, entry, deployment }: { s: Staging; name: string; entry: Record<string, any>; deployment?: RepoAsDeployment }) {
  const value = themesOf(entry, deployment);
  return (
    <InlineField
      kind="custom"
      label={`Theme labels of ${name}`}
      value={value}
      same={sameThemes}
      check={themesProblem}
      display={<ThemesShown value={value} />}
      changed={changed(s, ["repos", name, "themes"]) || changed(s, ["repos", name, "default_theme"])}
      reasons={[...s.reasons(`repo:${name}:themes`), ...s.reasons(`repo:${name}:default_theme`)]}
      readOnly={s.readOnly}
      input={(draft) => <ThemesInput name={name} deployment={deployment} tracker={typeof entry.tracker === "string" ? entry.tracker : undefined} {...draft} />}
      onCommit={(v: Themes) =>
        stageEntry(s, name, v.deployment ? { themes: undefined, default_theme: undefined } : { themes: v.themes, default_theme: v.default_theme || undefined })
      }
    />
  );
}

function ThemesShown({ value }: { value: Themes }) {
  const from = value.deployment ? <Text size="xs" c="dimmed">The deployment's, from config/theme_labels.json</Text> : null;
  if (!value.themes.length) return <Stack gap={0}><Text size="sm" c="dimmed">None</Text>{from}</Stack>;
  return (
    <Stack gap={2}>
      {value.themes.map((t, i) => (
        <Text key={i} size="sm">
          <Text span fw={500} size="sm">{t.label}</Text>: <Text span ff="monospace" size="xs">{t.paths.join(", ")}</Text>
        </Text>
      ))}
      {value.default_theme && <Text size="sm">Other work: <Text span fw={500} size="sm">{value.default_theme}</Text></Text>}
      {from}
    </Stack>
  );
}

// A theme's paths. Enter adds the typed path, and leaving the input adds one typed without Enter. Enter with nothing
// typed reaches the editor, which stages the themes.
function PathsInput({ label, value, onChange }: { label: string; value: string[]; onChange: (paths: string[]) => void }) {
  return (
    <TagsInput
      aria-label={label}
      size="xs"
      style={{ flex: 1, minWidth: 220 }}
      placeholder="A path, such as src/planner, Enter to add"
      value={value}
      onChange={(paths) => onChange(Array.from(new Set(paths.map((p) => p.trim()).filter(Boolean))))}
    />
  );
}

// tracker: the tracker the repo's entry names, whose labels the label fields offer; the default tracker's when it
// names none.
function ThemesInput({ name, deployment, tracker, value, onChange }: DraftProps<Themes> & { name: string; deployment?: RepoAsDeployment; tracker?: string }) {
  // Any edit makes the themes the repo's own.
  const edit = (changes: Partial<Themes>) => onChange({ ...value, ...changes, deployment: false });
  const setTheme = (at: number, changes: Partial<Theme>) => edit({ themes: value.themes.map((t, i) => (i === at ? { ...t, ...changes } : t)) });
  return (
    <Stack gap="xs">
      {value.themes.map((t, i) => (
        <Group key={i} gap="xs" align="flex-start" wrap="nowrap">
          <LabelInput label={`Label of theme ${i + 1} of ${name}`} value={t.label} onChange={(label) => setTheme(i, { label: label.trim() })} invalid={false} none={false} w={200} tracker={tracker} />
          <PathsInput label={`Paths of theme ${i + 1} of ${name}`} value={t.paths} onChange={(paths) => setTheme(i, { paths })} />
          <ActionIcon variant="subtle" color="red" aria-label={`Remove theme ${i + 1} of ${name}`} onClick={() => edit({ themes: value.themes.filter((_, at) => at !== i) })}>
            <IconTrash size={16} />
          </ActionIcon>
        </Group>
      ))}
      <Group gap="xs">
        <Button size="xs" variant="light" leftSection={<IconPlus size={14} />} onClick={() => edit({ themes: [...value.themes, { label: "", paths: [] }] })}>
          Add theme
        </Button>
        {!value.deployment && (
          <Button size="xs" variant="default" onClick={() => onChange({ themes: deployment?.themes ?? [], default_theme: deployment?.default_theme ?? "", deployment: true })}>
            Use the deployment's
          </Button>
        )}
      </Group>
      <Stack gap={2}>
        <Text size="xs" c="dimmed">Label of work no theme covers</Text>
        <LabelInput
          label={`Label of other work in ${name}`}
          value={value.default_theme}
          onChange={(label) => edit({ default_theme: label.trim() === NO_LABEL ? "" : label.trim() })}
          invalid={false}
          w={200}
          tracker={tracker}
        />
      </Stack>
    </Stack>
  );
}
