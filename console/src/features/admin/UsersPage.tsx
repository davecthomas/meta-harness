import { useState, type ReactNode } from "react";
import { useAccess } from "../../access";
import { InviteDialog } from "./InviteEmail";
import { UserActivity } from "./UserActivity";
import { InvitesTab } from "./InvitesTab";
import { Badge, Button, Group, Modal, NativeSelect, Paper, Stack, Table, Tabs, Text, TextInput } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { IconUserPlus } from "@tabler/icons-react";
import { api, type ConsoleUser } from "../../api";
import { DataTable, Empty, ErrorAlert, PageHeader, NameCell, usePageTitle } from "../../components/ui";
import { Refreshing } from "../../components/Refreshing";
import { ActionButton } from "../../components/ActionButton";
import { Failed } from "../../components/Failed";
import { Address } from "../../components/Address";
import { RowCards } from "../../components/RowCards";
import { useData } from "../../data";
import { useAction } from "../../action";
import { dateTimeWithZone } from "../../display";
import { TrustButton, TrustRecord } from "./TrustRecord";

// The console's users, for an admin: invite one, set each one's role, and end one's access. There is always an
// admin: the last one's row says why it cannot be changed, and the server refuses it too. Who may be invited, and the
// email an invite sends, are on the Invites tab (InvitesTab.tsx). Each tab shows to someone who reads its area.

// A Muxxy dev is a regular user who may also start goals on Muxxy's own repo, whose issues there need no one to read
// them first (planner/muxxy_devs.py).
const ROLES = [
  { value: "user", label: "Regular user" },
  { value: "muxxy_dev", label: "Muxxy dev" },
  { value: "admin", label: "Admin" },
];
const ROLE_LABEL: Record<string, string> = Object.fromEntries(ROLES.map((r) => [r.value, r.label]));
const STATUS_COLOR: Record<string, string> = { active: "teal", invited: "blue", deprovisioned: "gray" };
const STATUS_NAME: Record<string, string> = { active: "Active", invited: "Invited", deprovisioned: "Access ended" };

export function UsersPage() {
  usePageTitle("Users");
  const access = useAccess();
  // Someone who reads only invites never asks for the users.
  const { data: users, error: usersError, refreshing } = useData(access.reads("users") ? api.users() : null);
  // The domains an invite may go to, for the address the invite field suggests.
  const savedDomains = useData(access.reads("users") ? api.inviteDomains() : null).data;
  const me = useData(api.me()).data?.identity ?? "";
  const error = usersError;
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("user");
  // The user whose Deprovision was clicked once: a second click does it.
  const [confirming, setConfirming] = useState<string | null>(null);
  // The role a pick of the select is waiting on, either way: it changes only when the admin confirms.
  const [changing, setChanging] = useState<{ email: string; role: string; was: string } | null>(null);
  const asking = changing && roleChange(changing.email, changing.was, changing.role, me);
  const [params, setParams] = useSearchParams();
  const asked = params.get("tab");
  const tabs = [
    { value: "users", label: "Users", area: "users" },
    { value: "invites", label: "Invites", area: "invites" },
    { value: "activity", label: "User activity", area: "user_activity" },
  ].filter((t) => access.reads(t.area));
  const tab = tabs.find((t) => t.value === asked)?.value ?? tabs[0]?.value;
  const saved = savedDomains ?? [];
  // The form submits by its button or by Enter, and a change of role waits on the dialog's button.
  const invite = useAction();
  const change = useAction();

  const [inviting, setInviting] = useState<{ user: ConsoleUser; justInvited: boolean } | null>(null);
  // The Muxxy dev whose trust record is open.
  const [trusting, setTrusting] = useState<string | null>(null);
  // A link such as ?invite=pat%40example.com opens the dialog for that person once they are listed as invited.
  const linked = params.get("invite");
  const linkedUser = linked ? (users ?? []).find((u) => u.email === linked && u.status === "invited") : undefined;
  const dialog = inviting ?? (linkedUser ? { user: linkedUser, justInvited: false } : null);
  const closeDialog = () => {
    setInviting(null);
    if (!params.has("invite")) return;
    const next = new URLSearchParams(params);
    next.delete("invite");
    setParams(next);
  };
  const admins = (users ?? []).filter((u) => u.role === "admin" && u.status !== "deprovisioned").length;
  // The cells of one user's row, shared by the table and the phone cards. The suffix keeps labels apart.
  const parts = (u: ConsoleUser, suffix: string) => {
    const gone = u.status === "deprovisioned";
    const lastAdmin = u.role === "admin" && !gone && admins === 1;
    return {
      gone,
      name: <Text size="sm" fw={500} style={{ overflowWrap: "break-word" }}>{u.email}{u.email === me && <Text span size="xs" c="dimmed"> (you)</Text>}</Text>,
      role: gone ? (
        <Text size="sm" c="dimmed">{ROLE_LABEL[u.role] ?? "Regular user"}</Text>
      ) : (
        <Stack gap={2}>
          <NativeSelect
            aria-label={`Role of ${u.email}${suffix}`}
            size="xs"
            w={124}
            data={ROLES}
            value={u.role}
            disabled={lastAdmin}
            onChange={(e) => {
              change.clear();
              setChanging({ email: u.email, role: e.currentTarget.value, was: u.role });
            }}
          />
          {lastAdmin && <Text size="sm" c="dimmed">The only admin: make someone else an admin first.</Text>}
        </Stack>
      ),
      // Empty for anyone but a Muxxy dev.
      trust: u.trust_level ? <TrustButton email={`${u.email}${suffix}`} level={u.trust_level} share={u.trust_share} onOpen={() => setTrusting(u.email)} /> : null,
      status: (
        <Stack gap={2} align="flex-start">
          <Badge color={STATUS_COLOR[u.status] ?? "gray"} variant="light" tt="none">{STATUS_NAME[u.status] ?? u.status}</Badge>
          {u.status === "invited" && u.invite_sent_at === null && <Text size="xs" c="orange">Not sent yet</Text>}
          {u.status === "invited" && u.invite_sent_at && <Text size="xs" c="dimmed">Sent {dateTimeWithZone(u.invite_sent_at)}</Text>}
        </Stack>
      ),
      by: <Text size="sm" c="dimmed"><Address of={u.invited_by} />, {dateTimeWithZone(u.invited_at)}</Text>,
      last: <Text size="sm" c="dimmed">{u.last_sign_in_at ? dateTimeWithZone(u.last_sign_in_at) : "Never"}</Text>,
      actions: (
        <>
          {u.status === "invited" && <Button size="compact-xs" variant={u.invite_sent_at === null ? "filled" : "default"} onClick={() => setInviting({ user: u, justInvited: false })}>Email invite</Button>}
          {gone ? (
            <ActionButton size="compact-xs" variant="light" doing="Inviting…" run={async (run) => setInviting({ user: await run(api.inviteUser(u.email, u.role)), justInvited: true })}>Invite again</ActionButton>
          ) : confirming === u.email ? (
            <ActionButton
              size="compact-xs"
              color="red"
              doing="Ending…"
              run={async (run) => {
                await run(api.deprovisionUser(u.email));
                setConfirming(null);
              }}
            >
              Confirm: end their access
            </ActionButton>
          ) : (
            <Button size="compact-xs" variant="light" color="red" disabled={lastAdmin} onClick={() => setConfirming(u.email)}>
              {u.status === "invited" ? "Remove" : "End access"}
            </Button>
          )}
        </>
      ),
    };
  };
  return (
    <>
      <PageHeader title="Users" actions={tab === "users" && <Refreshing on={refreshing} />} />
      {/* The people, and how each one uses Muxxy over time. */}
      <Tabs value={tab} onChange={(value) => setParams(value && value !== "users" ? { tab: value } : {})} keepMounted={false} mb="md">
        <Tabs.List>
          {tabs.map((t) => <Tabs.Tab key={t.value} value={t.value}>{t.label}</Tabs.Tab>)}
        </Tabs.List>
      </Tabs>
      {tab === "invites" && <InvitesTab />}
      {tab === "activity" && <UserActivity devs={users?.filter((u) => u.role === "muxxy_dev" && u.status !== "deprovisioned").length} />}
      {tab === "users" && <ErrorAlert error={error} />}
      <TrustRecord email={trusting} onClose={() => setTrusting(null)} />
      {dialog && <InviteDialog email={dialog.user.email} by={dialog.user.invited_by} byName={(users ?? []).find((u) => u.email === dialog.user.invited_by)?.first_name} justInvited={dialog.justInvited} onClose={closeDialog} />}
      <Modal opened={changing !== null} onClose={() => !change.busy && setChanging(null)} title={asking?.title} centered>
        <Stack>
          <Text size="sm">{asking?.says}</Text>
          {change.failed && <Failed failure={change.failed} />}
          <Group justify="flex-end">
            <Button variant="default" disabled={change.busy} onClick={() => setChanging(null)}>Cancel</Button>
            <Button
              color={asking?.loses ? "red" : undefined}
              loading={change.busy}
              aria-busy={change.busy || undefined}
              onClick={async () => {
                const target = changing;
                if (target && (await change.act((run) => run(api.setUserRole(target.email, target.role))))) setChanging(null);
              }}
            >
              {asking?.confirm}
            </Button>
          </Group>
        </Stack>
      </Modal>
      {tab === "users" && (
      <>
      <Paper p="md" mb="lg" withBorder maw={720}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void invite.act(async (run) => {
              const user = await run(api.inviteUser(email.trim(), role));
              setEmail("");
              setRole("user");
              setInviting({ user, justInvited: true });
            });
          }}
        >
          <Group gap="sm" align="flex-end">
            <TextInput label="Invite a user" placeholder={`name@${saved[0] ?? "example.com"}`} value={email} onChange={(e) => setEmail(e.currentTarget.value)} style={{ flex: "1 1 220px" }} />
            <NativeSelect label="Role" data={ROLES} value={role} onChange={(e) => setRole(e.currentTarget.value)} />
            <Button
              type="submit"
              loading={invite.busy}
              aria-busy={invite.busy || undefined}
              disabled={!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())}
              leftSection={<IconUserPlus size={16} />}
            >
              Invite
            </Button>
          </Group>
          {invite.failed && <Failed failure={invite.failed} />}
          <Text size="sm" c="dimmed" mt="xs">You send the invite from your own mail. After you press Invite, Muxxy shows the email with buttons that copy it and open a draft. Until you use one, their row says Not sent yet.</Text>
        </form>
      </Paper>
      {users && users.length === 0 && <Empty>No one has been invited yet. Until someone is, only the admins in the deployment's MH_CONSOLE_ADMINS setting can sign in. Invite an account above to manage access here.</Empty>}
      {users && users.length > 0 && (
        <RowCards
          table={
            <DataTable head={["User", "Role", "Trust", "Status", "Invited by", "Last sign-in", ""]}>
              {users.map((u) => {
                const { gone, name, role, trust, status, by, last, actions } = parts(u, "");
                return (
                  <Table.Tr key={u.email} data-testid={`user-${u.email}`} opacity={gone ? 0.6 : 1}>
                    <NameCell>{name}</NameCell>
                    <Table.Td>{role}</Table.Td>
                    <Table.Td>{trust}</Table.Td>
                    <Table.Td>{status}</Table.Td>
                    <Table.Td>{by}</Table.Td>
                    <Table.Td miw={116}>{last}</Table.Td>
                    <Table.Td><Group gap="xs" justify="flex-end">{actions}</Group></Table.Td>
                  </Table.Tr>
                );
              })}
            </DataTable>
          }
          cards={users.map((u) => {
            const { name, role, trust, status, by, last, actions } = parts(u, " (card)");
            return {
              key: `user-${u.email}`,
              name,
              fields: [["Role", role], ...(trust ? [["Trust", trust] as [string, ReactNode]] : []), ["Status", status], ["Invited by", by], ["Last sign-in", last]],
              actions,
            };
          })}
        />
      )}
      </>
      )}
    </>
  );
}

// What ends on Muxxy's own repo when someone who may work there becomes a regular user (planner/former_devs.py).
function workEnds(their: string, repo: string): string {
  return `Muxxy pauses ${their} goals on ${repo}, cancels ${their} tasks there and closes ${their} open pull requests there.`;
}

// What the dialog asks before a role changes: what the user gains or loses. Either way a slip of the select
// changes nothing until the admin confirms, and an admin who takes their own role away is told they lose this page.
// loses: whether the change takes something away, which the confirm button shows in red.
function roleChange(
  email: string,
  was: string,
  role: string,
  me: string,
): { title: string; says: string; confirm: string; loses: boolean } {
  if (role === "admin") {
    return {
      title: "Make this user an admin?",
      says: `${email} will be able to change the configuration, use the kill switch and open the sysadmin pages.`,
      confirm: "Make admin",
      loses: false,
    };
  }
  const dev = "start goals that change Muxxy's own code, and Muxxy works on the issues they write there";
  if (was === "admin") {
    const loses = "no longer be able to change the configuration, use the kill switch or open the sysadmin pages.";
    const their = email === me ? "your" : "their";
    const then = role === "muxxy_dev" ? ` They can still ${dev}.` : ` ${workEnds(their, "its own repo")}`;
    const confirm = role === "muxxy_dev" ? "Make Muxxy dev" : "Make regular user";
    if (email === me) {
      return {
        title: role === "muxxy_dev" ? "Make yourself a Muxxy dev?" : "Make yourself a regular user?",
        says: `You will ${loses}${then} You lose this page, and only another admin can make you an admin again.`,
        confirm,
        loses: true,
      };
    }
    const title = role === "muxxy_dev" ? "Make this admin a Muxxy dev?" : "Make this user a regular user?";
    return { title, says: `${email} will ${loses}${then}`, confirm, loses: true };
  }
  if (role === "muxxy_dev") {
    return {
      title: "Make this user a Muxxy dev?",
      says: `${email} will be able to ${dev} without anyone reading them first. Once trusted, they can approve other Muxxy devs' changes, and their own changes can go live with no second person.`,
      confirm: "Make Muxxy dev",
      loses: false,
    };
  }
  return {
    title: "Make this Muxxy dev a regular user?",
    says: `${email} will no longer be able to start goals on Muxxy's own repo. ${workEnds("their", "that repo")} Issues they write there will wait for a Muxxy dev to read them. Their trust starts over.`,
    confirm: "Make regular user",
    loses: true,
  };
}
