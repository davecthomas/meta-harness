import { IconLayoutDashboard } from "@tabler/icons-react";
import { Overview } from "./Overview";
import type { Feature } from "../types";

export const feature: Feature = {
  routes: [{ path: "/", element: <Overview /> }],
  // names: the Overview's question box. The header's controls have no page of their own, so the Overview names
  // theirs: the inbox, which shows what the Overview lists in full, and the kill switch, whose old address leads
  // here. A celebration (features/celebrate) has no page either: it shows over whichever page is open.
  nav: [{ section: "Operate", label: "Overview", says: "What needs you now, what Muxxy is doing, and the kill switch.", phrases: ["go home", "open the overview", "show me what needs me", "take me to the start page"], to: "/", icon: IconLayoutDashboard, keys: "g o", names: ["overviewAsk", "markInformsRead", "setKillSwitch", "setKillSwitchMode", "markNoticeSeen"] }],
};
