import { useEffect, type ReactNode } from "react";
import { Anchor, Code, List, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { Link, Navigate, useLocation, useParams } from "react-router-dom";
import { Splash } from "../../brand/Splash";
import { PageHeader, usePageTitle } from "../../components/ui";
import { MOVED, TOPICS, type Block } from "./topics";
import { useAccess } from "../../access";

// Help is one page: every topic in reading order, with a link to each at the top. A link to a topic
// (/help#spend-limits) opens the page there. A topic about an area of the access table shows to those who read it.

// A link, [words](address), or code between backticks (\x60), in a topic string. Written as \x60, since the
// check of the console strings (tests/outbound/test_fixed_strings.py) reads a lone backtick as one that opens a string.
const MARKS = /\[([^\]]+)\]\(([^)\s]+)\)|\x60([^\x60]+)\x60/g;

// Where a link in a topic leads, as the router takes it: #slug is another topic, and the rest is a page.
export const addressOf = (target: string): string => (target.startsWith("#") ? `/help${target}` : target);

// Every link in a string, by its address as written. For the tests, so they read links as the page does.
export const linksIn = (text: string): string[] => [...text.matchAll(MARKS)].flatMap((m) => (m[2] ? [m[2]] : []));

// A topic's string with its links and code drawn.
function Marked({ text }: { text: string }) {
  const parts: ReactNode[] = [];
  let at = 0;
  for (const found of text.matchAll(MARKS)) {
    parts.push(text.slice(at, found.index));
    parts.push(
      found[2]
        ? <Anchor key={found.index} component={Link} to={addressOf(found[2])} inherit>{found[1]}</Anchor>
        : <Code key={found.index} fz="0.9em">{found[3]}</Code>,
    );
    at = found.index + found[0].length;
  }
  return <>{parts}{text.slice(at)}</>;
}

function Shown({ block }: { block: Block }) {
  if (block.kind === "heading") return <Title order={3} size="h5" mt="sm">{block.text}</Title>;
  if (block.kind === "steps" || block.kind === "list") {
    return (
      <List type={block.kind === "steps" ? "ordered" : "unordered"} spacing="xs" size="md" pr="md">
        {block.items.map((item) => <List.Item key={item}><Marked text={item} /></List.Item>)}
      </List>
    );
  }
  if (block.kind === "terms") {
    return (
      <Stack gap="sm">
        {block.items.map(([term, says]) => (
          <div key={term}>
            <Text fw={700}><Marked text={term} /></Text>
            <Text><Marked text={says} /></Text>
          </div>
        ))}
      </Stack>
    );
  }
  return <Text><Marked text={block.text} /></Text>;
}

export function HelpPage() {
  usePageTitle("Help");
  const { hash, key } = useLocation();
  const asked = hash.slice(1);
  const moved = MOVED[asked];
  const access = useAccess();
  const topics = TOPICS.filter((t) => !t.area || access.reads(t.area));
  // The key changes on every press, so a link to the topic already in the address scrolls back to it.
  useEffect(() => {
    if (asked) document.getElementById(asked)?.scrollIntoView?.();
  }, [asked, key]);
  if (moved) return <Navigate to={`/help#${moved}`} replace />;
  return (
    <Stack maw={720} gap="xl">
      <PageHeader title="Help" />
      {/* Help opens on the octopus: it plays in full the first time in a session, then stays settled. */}
      <Splash where="help" />
      <SimpleGrid cols={{ base: 1, xs: 2 }} spacing="md" verticalSpacing={6} component="nav" aria-label="Help topics" data-testid="help-sections">
        {topics.map((t) => <Anchor key={t.slug} component={Link} to={`/help#${t.slug}`} size="sm">{t.title}</Anchor>)}
      </SimpleGrid>
      {topics.map((t) => (
        <Stack key={t.slug} gap="sm" component="section" id={t.slug} style={{ scrollMarginTop: 72 }}>
          <Title order={2} size="h3">{t.title}</Title>
          {t.blocks.map((block, n) => <Shown key={n} block={block} />)}
        </Stack>
      ))}
    </Stack>
  );
}

// An address from when each topic had a page of its own opens the one page at that topic, under its name today.
export function OldTopic() {
  const { slug = "" } = useParams();
  const now = MOVED[slug] ?? slug;
  return <Navigate to={TOPICS.some((t) => t.slug === now) ? `/help#${now}` : "/help"} replace />;
}
