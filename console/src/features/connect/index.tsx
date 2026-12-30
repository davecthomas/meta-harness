import { ConnectPage } from "./ConnectPage";
import type { Feature } from "../types";

// An AI app a person connects to Muxxy: the page the app's sign-in opens, where the person allows it. The list of
// connected apps lives on the Settings page (ConnectedApps.tsx).
export const feature: Feature = {
  routes: [{ path: "/connect", element: <ConnectPage /> }],
  nav: [],
};
