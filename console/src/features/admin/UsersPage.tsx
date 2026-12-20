import { useState } from "react";
import { InviteDialog, InviteEmailEditor } from "./InviteEmail";
import { UserActivity } from "./UserActivity";
import { Badge, Button, Group, Modal, NativeSelect, Paper, Stack, Table, Tabs, Text, TextInput } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { IconUserPlus } from "@tabler/icons-react";
import { api, type ConsoleUser } from "../../api";
import { DataTable, Empty, ErrorAlert, PageHeader, when, NameCell, usePageTitle } from "../../components/ui";
import { Refreshing } from "../../components/Refreshing";
import { ActionButton } from "../../components/ActionButton";
import { Failed } from "../../components/Failed";
import { RowCards } from "../../components/RowCards";
import { useData } from "../../data";
import { useAction } from "../../action";

// The console's users, for an admin: invite one, set each one's role, and end one's access. There is always an
// admin: the last one's row says why it cannot be changed, and the server refuses it too.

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
  const { data: users, error: usersError, refreshing } = useData(api.users());
  const { data: savedDomains, error: domainsError } = useData(api.inviteDomains());
  const me = useData(api.me()).data?.identity ?? "";
  const error = usersError ?? domainsError;
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("user");
  // The user whose Deprovision was clicked once: a second click does it.
  const [confirming, setConfirming] = useState<string | null>(null);
  // The role a pick of the select is waiting on, either way: it changes only when the admin confirms.
  const [changing, setChanging] = useState<{ email: string; role: string; was: string } | null>(null);
  const asking = changing && roleChange(changing.email, changing.was, changing.role, me);
  const [params, setParams] = useSearchParams();
  const asked = params.get("tab");
  const tab = asked === "email" || asked === "activity" ? asked : "users";

  // The domains an invite may go to, as the admin types them, or null to show them as they were last saved.
  const [typed, setTyped] = useState<string | null>(null);
  const saved = savedDomains ?? [];
  const domains = typed ?? saved.join(", ");
  const typedDomains = domains.split(/[\s,]+/).map((d) => d.trim().toLowerCase().replace(/^@/, "")).filter(Boolean);
  // The two forms submit by their button or by Enter, and a change of role waits on the dialog's button.
  const invite = useAction();
  const saveDomains = useAction();
  const change = useAction();

  const [inviting, setInviting] = useState<ConsoleUser | null>(null);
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
            w={150}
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
      status: <Badge color={STATUS_COLOR[u.status] ?? "gray"} variant="light" tt="none">{STATUS_NAME[u.status] ?? u.status}</Badge>,
      by: <Text size="sm" c="dimmed">{u.invited_by}, {when(u.invited_at)}</Text>,
      last: <Text size="sm" c="dimmed">{u.last_sign_in_at ? when(u.last_sign_in_at) : "Never"}</Text>,
      actions: (
        <>
          {u.status === "invited" && <Button size="compact-xs" onClick={() => setInviting(u)}>Email invite</Button>}
          {gone ? (
            <ActionButton size="compact-xs" variant="light" doing="Inviting…" run={(run) => run(api.inviteUser(u.email, u.role))}>Invite again</ActionButton>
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
      {/* The people, the email an invite sends them, whose words are the sysadmin's to write here, and how each one
          uses Muxxy over time. */}
      <Tabs value={tab} onChange={(value) => setParams(value && value !== "users" ? { tab: value } : {})} keepMounted={false} mb="md">
        <Tabs.List>
          <Tabs.Tab value="users">Users</Tabs.Tab>
          <Tabs.Tab value="email">Invite email</Tabs.Tab>
          <Tabs.Tab value="activity">User activity</Tabs.Tab>
        </Tabs.List>
      </Tabs>
      {tab === "email" && <InviteEmailEditor />}
      {tab === "activity" && <UserActivity />}
      {tab === "users" && <ErrorAlert error={error} />}
      {inviting && <InviteDialog email={inviting.email} by={inviting.invited_by} byName={(users ?? []).find((u) => u.email === inviting.invited_by)?.first_name} onClose={() => setInviting(null)} />}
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
              await run(api.inviteUser(email.trim(), role));
              setEmail("");
              setRole("user");
            });
          }}
        >
          <Group gap="sm" align="flex-end">
            <TextInput label="Invite a user" placeholder={`name@${saved[0] ?? "example.com"}`} value={email} onChange={(e) => setEmail(e.currentTarget.value)} style={{ flex: 1 }} />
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
          <Text size="sm" c="dimmed" mt="xs">You send the invite from your own mail. After you invite someone, press Email invite on their row. It shows the email, copies it and opens a draft in your mail program.</Text>
        </form>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void saveDomains.act(async (run) => {
              await run(api.setInviteDomains(typedDomains));
              setTyped(null);
            });
          }}
        >
          <Group gap="sm" align="flex-end" mt="md">
            <TextInput label="Only allow invites to these email domains" placeholder="example.com, partner.org" value={domains} onChange={(e) => setTyped(e.currentTarget.value)} style={{ flex: 1 }} />
            <Button
              type="submit"
              variant="default"
              loading={saveDomains.busy}
              aria-busy={saveDomains.busy || undefined}
              disabled={typedDomains.length === 0 || typedDomains.join(",") === saved.join(",")}
            >
              Save
            </Button>
          </Group>
          {saveDomains.failed && <Failed failure={saveDomains.failed} />}
        </form>
      </Paper>
      {users && users.length === 0 && <Empty>No one has been invited yet. Until someone is, only the admins in the deployment's MH_CONSOLE_ADMINS setting can sign in. Invite an account above to manage access here.</Empty>}
      {users && users.length > 0 && (
        <RowCards
          table={
            <DataTable head={["User", "Role", "Status", "Invited by", "Last sign-in", ""]}>
              {users.map((u) => {
                const { gone, name, role, status, by, last, actions } = parts(u, "");
                return (
                  <Table.Tr key={u.email} data-testid={`user-${u.email}`} opacity={gone ? 0.6 : 1}>
                    <NameCell>{name}</NameCell>
                    <Table.Td>{role}</Table.Td>
                    <Table.Td>{status}</Table.Td>
                    <Table.Td>{by}</Table.Td>
                    <Table.Td>{last}</Table.Td>
                    <Table.Td><Group gap="xs" justify="flex-end" wrap="nowrap">{actions}</Group></Table.Td>
                  </Table.Tr>
                );
              })}
            </DataTable>
          }
          cards={users.map((u) => {
            const { name, role, status, by, last, actions } = parts(u, " (card)");
            return {
              key: `user-${u.email}`,
              name,
              fields: [["Role", role], ["Status", status], ["Invited by", by], ["Last sign-in", last]],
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
    const keeps = role === "muxxy_dev" ? ` They can still ${dev}.` : "";
    const confirm = role === "muxxy_dev" ? "Make Muxxy dev" : "Make regular user";
    if (email === me) {
      return {
        title: role === "muxxy_dev" ? "Make yourself a Muxxy dev?" : "Make yourself a regular user?",
        says: `You will ${loses}${keeps} You lose this page, and only another admin can make you an admin again.`,
        confirm,
        loses: true,
      };
    }
    const title = role === "muxxy_dev" ? "Make this admin a Muxxy dev?" : "Make this user a regular user?";
    return { title, says: `${email} will ${loses}${keeps}`, confirm, loses: true };
  }
  if (role === "muxxy_dev") {
    return {
      title: "Make this user a Muxxy dev?",
      says: `${email} will be able to ${dev} without anyone reading them first.`,
      confirm: "Make Muxxy dev",
      loses: false,
    };
  }
  return {
    title: "Make this Muxxy dev a regular user?",
    says: `${email} will no longer be able to start goals on Muxxy's own repo. Issues they write there will wait for a Muxxy dev to read them.`,
    confirm: "Make regular user",
    loses: true,
  };
}
