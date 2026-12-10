import { useState } from "react";
import { InviteDialog, InviteEmailEditor } from "./InviteEmail";
import { Badge, Button, Group, Loader, Modal, NativeSelect, Paper, Stack, Table, Tabs, Text, TextInput } from "@mantine/core";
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

const ROLES = [{ value: "user", label: "Regular user" }, { value: "admin", label: "Admin" }];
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
  // The user a pick of Admin is waiting on: the role changes only when the admin confirms.
  const [promoting, setPromoting] = useState<string | null>(null);
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "email" ? "email" : "users";

  // The domains an invite may go to, as the admin types them, or null to show them as they were last saved.
  const [typed, setTyped] = useState<string | null>(null);
  const saved = savedDomains ?? [];
  const domains = typed ?? saved.join(", ");
  const typedDomains = domains.split(/[\s,]+/).map((d) => d.trim().toLowerCase().replace(/^@/, "")).filter(Boolean);
  // The two forms submit by their button or by Enter, and making a user an admin waits on the dialog's button.
  const invite = useAction();
  const saveDomains = useAction();
  const promote = useAction();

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
        <Text size="sm" c="dimmed">{u.role === "admin" ? "Admin" : "Regular user"}</Text>
      ) : (
        <Stack gap={2}>
          <RoleSelect
            user={u}
            label={`Role of ${u.email}${suffix}`}
            disabled={lastAdmin}
            onAdmin={() => {
              promote.clear();
              setPromoting(u.email);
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
      {/* The people, and the email an invite sends them: its words are the sysadmin's to write, here. */}
      <Tabs value={tab} onChange={(value) => setParams(value === "email" ? { tab: "email" } : {})} keepMounted={false} mb="md">
        <Tabs.List>
          <Tabs.Tab value="users">Users</Tabs.Tab>
          <Tabs.Tab value="email">Invite email</Tabs.Tab>
        </Tabs.List>
      </Tabs>
      {tab === "email" && <InviteEmailEditor />}
      {tab === "users" && <ErrorAlert error={error} />}
      {inviting && <InviteDialog email={inviting.email} by={inviting.invited_by} byName={(users ?? []).find((u) => u.email === inviting.invited_by)?.first_name} onClose={() => setInviting(null)} />}
      <Modal opened={promoting !== null} onClose={() => !promote.busy && setPromoting(null)} title="Make this user an admin?" centered>
        <Stack>
          <Text size="sm">{promoting} will be able to change the configuration, use the kill switch and open the sysadmin pages.</Text>
          {promote.failed && <Failed failure={promote.failed} />}
          <Group justify="flex-end">
            <Button variant="default" disabled={promote.busy} onClick={() => setPromoting(null)}>Cancel</Button>
            <Button
              loading={promote.busy}
              aria-busy={promote.busy || undefined}
              onClick={async () => {
                const target = promoting;
                if (target && (await promote.act((run) => run(api.setUserRole(target, "admin"))))) setPromoting(null);
              }}
            >
              Make admin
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

// A user's role. Picking Admin asks first (`onAdmin`); picking Regular user sends at once. The select is busy
// from the pick until the list shows the new role, and a failure shows under it.
function RoleSelect({ user, label, disabled, onAdmin }: { user: ConsoleUser; label: string; disabled: boolean; onAdmin: () => void }) {
  const { busy, failed, act } = useAction();
  return (
    <Stack gap={2}>
      <Group gap={6} wrap="nowrap">
        <NativeSelect
          aria-label={label}
          aria-busy={busy || undefined}
          size="xs"
          w={150}
          data={ROLES}
          value={user.role}
          disabled={busy || disabled}
          onChange={(e) => {
            const next = e.currentTarget.value;
            if (next === "admin") onAdmin();
            else void act((run) => run(api.setUserRole(user.email, next)));
          }}
        />
        {busy && <Loader size={14} aria-label="Saving" />}
      </Group>
      {failed && <Failed failure={failed} />}
    </Stack>
  );
}
