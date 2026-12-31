import { Link } from "react-router-dom";
import { Anchor, Group, Stack, Text } from "@mantine/core";
import { ActionButton } from "../../components/ActionButton";
import { Notice } from "../../components/Notice";
import { celebrateApi, type Notice as Told } from "./api";

// The notices the person closes (planner/notices.py, a kind it does not celebrate), such as a sysadmin's stop of one
// of their goals: each names what it links to and says its line, at the top of every page until the person closes
// it. Showing one marks nothing, unlike a celebration: it stays on this page, the next and every device. Close marks
// it seen everywhere, through the one send that marks a notice seen, and a close that fails says so beside it.
export function Notices({ notices }: { notices: Told[] }) {
  if (!notices.length) return null;
  return (
    <div className="notices" data-testid="notices">
      {notices.map((notice) => (
        <PlainNotice key={notice.key} notice={notice} />
      ))}
    </div>
  );
}

function PlainNotice({ notice }: { notice: Told }) {
  const label = notice.label || notice.link;
  const outside = /^https?:/.test(notice.link);
  return (
    <Notice tone="quiet" className="notice-card" px="md" py="sm" role="status" data-testid="notice" data-kind={notice.kind}>
      <Group gap="sm" wrap="nowrap" align="flex-start" justify="space-between">
        <Stack gap={4}>
          {notice.link &&
            (outside ? (
              <Anchor href={notice.link} target="_blank" rel="noopener noreferrer" size="sm" fw={500}>{label}</Anchor>
            ) : (
              <Anchor component={Link} to={notice.link} size="sm" fw={500}>{label}</Anchor>
            ))}
          <Text size="sm">{notice.says}</Text>
        </Stack>
        <ActionButton size="xs" variant="default" doing="Closing…" run={(run) => run(celebrateApi.markNoticeSeen(notice.key))}>
          Close
        </ActionButton>
      </Group>
    </Notice>
  );
}
