import { useEffect, useState } from "react";
import { Anchor, Button, Group, Loader, Paper, SimpleGrid, Stack, Tabs, Text, Textarea } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { api, type PublicPage } from "../../api";
import { useData } from "../../data";
import { Refreshing } from "../../components/Refreshing";
import { SideScroll } from "../../components/SideScroll";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { errorOpen } from "../../components/ReadFailed";
import { ActionButton } from "../../components/ActionButton";
import { useAction } from "../../action";
import { Holds, useAccess, useMayChange } from "../../access";
import { useLatestAction } from "../goals/useLatestAction";

// The privacy policy and the terms of service: the two pages anyone can read without signing in, at /privacy
// and /terms. Google's sign-in screen links to them. The sysadmin writes each one here, in Markdown, with the
// page as a visitor will see it beside the text. The planner draws the page, for the preview and for visitors
// alike, so the two cannot differ. Everyone else reads each page here (the access table's public_pages area), with
// the published page beside it and nothing to change.

export type { PublicPage };

// How long the sysadmin stops typing before the preview is drawn again.
export const PREVIEW_WAIT_MS = 400;

export function PublicPagesPage() {
  usePageTitle("Privacy and terms");
  const { data: found, error, refreshing } = useData(api.publicPages());
  const pages = found?.pages ?? null;
  const [params, setParams] = useSearchParams();
  const shown = pages?.find((p) => p.name === params.get("page")) ?? pages?.[0];
  return (
    <Holds level={useAccess().level("public_pages")}>
      <PageHeader title="Privacy and terms" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error && `The pages could not be read: ${error}`} />
      {pages && shown && (
        <>
          <Tabs value={shown.name} onChange={(name) => setParams(name ? { page: name } : {})} mb="md">
            {/* Each tab is named by the service, so on a phone the bar scrolls sideways, as every tab bar does. */}
            <SideScroll chosen={shown.name}>
              <Tabs.List>
                {pages.map((p) => <Tabs.Tab key={p.name} value={p.name}>{p.title}</Tabs.Tab>)}
              </Tabs.List>
            </SideScroll>
          </Tabs>
          <PageEditor key={shown.name} page={shown} limit={found?.max_chars ?? 20000} />
        </>
      )}
    </Holds>
  );
}

function PageEditor({ page, limit }: { page: PublicPage; limit: number }) {
  // What the sysadmin typed, or null where they typed nothing since the last save: that shows the saved text.
  const [draft, setBody] = useState<string | null>(null);
  const body = draft ?? page.body;
  const [html, setHtml] = useState("");
  // Why the newest preview could not be drawn, said beside the preview until one is drawn.
  const [unpreviewed, setUnpreviewed] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  // While one send is out, nothing else on the form changes: the draft stays as it was sent.
  const saving = useAction();
  const restoring = useAction();
  const sending = saving.busy || restoring.busy;
  // A reader's text never changes, so the preview beside it is the published page, and nothing is sent.
  const changes = useMayChange();
  // The preview is sent as the sysadmin types, so a send may start while an older one is out.
  const { busy: drawing, start: draw } = useLatestAction();
  // The preview follows the text, a moment after the typing stops. An answer to older text is dropped.
  useEffect(() => {
    if (!changes) return;
    if (!body.trim()) {
      setHtml("");
      setUnpreviewed(null);
      return;
    }
    let current = true;
    const waiting = setTimeout(() => {
      draw((run) =>
        run(api.previewPublicPage(page.name, body)).then(
          (drawn) => {
            if (!current) return;
            setHtml(drawn.html);
            setUnpreviewed(null);
          },
          (err) => current && setUnpreviewed(`Muxxy could not draw the preview: ${errorOpen(err)}. Keep typing to try again.`),
        ),
      );
    }, PREVIEW_WAIT_MS);
    return () => {
      current = false;
      clearTimeout(waiting);
    };
  }, [page.name, body, draw, changes]);
  const changed = body !== page.body;
  // Each send's answer is the page as it now stands, which the page shows before the draft goes.
  const settle = (said: string) => {
    setBody(null);
    setDone(said);
  };
  const address = `${window.location.origin}${page.path}`;
  return (
    <Paper p="md" withBorder data-testid="public-page-editor">
      <SimpleGrid cols={{ base: 1, md: 2 }} spacing="lg">
        <Stack gap="sm">
          <Textarea
            label={`Text of the ${page.title.toLowerCase()}`}
            description="Plain text. Markdown works: # and ## for headings, **bold**, - for a list, [words](https://address) for a link."
            value={body}
            readOnly={sending || !changes}
            onChange={(e) => setBody(e.currentTarget.value)}
            maxLength={limit}
            autosize
            minRows={18}
            maxRows={30}
            styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)", fontSize: 13 } }}
          />
          <Group gap="xs">
            <ActionButton
              action={saving}
              doing="Saving…"
              disabled={!changed || !body.trim() || restoring.busy}
              run={async (run) => {
                setDone(null);
                await run(api.savePublicPage(page.name, body));
                settle("Saved. Visitors see this text now.");
              }}
            >
              Save
            </ActionButton>
            {changed && <Button variant="default" disabled={sending} onClick={() => setBody(null)}>Undo my changes</Button>}
            {!page.shipped && (
              <ActionButton
                action={restoring}
                disabled={saving.busy}
                variant="default"
                doing="Restoring…"
                run={async (run) => {
                  setDone(null);
                  await run(api.resetPublicPage(page.name));
                  settle("The page is back to the text Muxxy came with.");
                }}
              >
                Use Muxxy&apos;s own text
              </ActionButton>
            )}
          </Group>
          {done && <Text size="sm" data-testid="public-page-saved">{done}</Text>}
          <Text size="xs" c="dimmed" data-testid="public-page-source">
            {page.shipped ? "This is the text Muxxy came with." : `Last saved by ${page.saved_by}${page.saved_at ? ` on ${new Date(page.saved_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}` : ""}.`}
          </Text>
        </Stack>
        <Stack gap={4}>
          <Group gap={6}>
            <Text size="sm" fw={600}>Preview</Text>
            {drawing && (
              <Group gap={4} data-testid="public-page-drawing">
                <Loader size={12} />
                <Text size="xs" c="dimmed">Drawing…</Text>
              </Group>
            )}
          </Group>
          {unpreviewed && <Text size="xs" c="red" role="alert" data-testid="public-page-preview-failed">{unpreviewed}</Text>}
          <Text size="xs" c="dimmed">
            Anyone can read this page at <Anchor href={page.path} target="_blank" rel="noreferrer" size="xs" data-testid="public-page-address">{address}</Anchor>
          </Text>
          <iframe title={`The ${page.title.toLowerCase()} page`} {...(changes ? { srcDoc: html } : { src: page.path })} sandbox="" style={{ width: "100%", height: "70vh", border: "1px solid var(--mantine-color-default-border)", borderRadius: 8, background: "#ffffff" }} />
        </Stack>
      </SimpleGrid>
    </Paper>
  );
}
