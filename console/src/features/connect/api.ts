import { read, send, shows } from "../../client";

// An AI app that asks to connect, as the edge read it from the sealed request the page was opened with
// (src/meta_harness/edge/connect_oauth.py). app: the name the app gave itself. host: where the browser goes back
// to. this_computer: whether that is a program on the person's own computer. who: the person signed in.
export interface ConnectDetails {
  app: string;
  host: string;
  this_computer: boolean;
  who: string;
}

// One app the person connected, from GET /v1/me/connections. Never its tokens.
export interface ConnectedApp {
  id: string;
  app: string;
  created_at: string;
  last_used_at: string | null;
}

export interface ConnectedAppList {
  connections: ConnectedApp[];
}

// Where the edge says to send the browser once the person has chosen: back to the app.
interface Chosen {
  redirect: string;
}

// An app's first use is told, and no later one: when an app was last used is as it was when the page read it.
const connectedApps = () => read<ConnectedAppList>("/v1/me/connections", { on: ["account"] });

// The connect feature's calls; src/api.ts spreads them into `api`.
export const connectApi = {
  // The request goes in the body, so it is in no address and no log. A request the edge cannot read is answered 422.
  connectDetails: (request: string) => read<ConnectDetails>("/auth/connect/details", { on: [] }, undefined, { request }),
  // Makes the connection. The app holds nothing until it trades the code in the address for its tokens.
  connectAllow: (request: string) =>
    send<Chosen>("/auth/connect/allow", { method: "POST", body: JSON.stringify({ request }) }, { changes: [{ kinds: ["account"] }] }),
  connectCancel: (request: string) => send<Chosen>("/auth/connect/cancel", { method: "POST", body: JSON.stringify({ request }) }, {}),
  connectedApps,
  // The answer is the apps still connected, which every part showing them shows at once.
  disconnectApp: (id: string) =>
    send<ConnectedAppList>(`/v1/me/connections/${id}`, { method: "DELETE" }, { shows: shows(connectedApps(), (now: ConnectedAppList) => now) }),
};
