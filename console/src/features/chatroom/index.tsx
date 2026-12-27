import { IconMessages } from "@tabler/icons-react";
import type { Feature } from "../types";
import { ChatroomPage } from "./ChatroomPage";
import { SUBTITLE } from "./subtitle";

export const feature: Feature = {
  routes: [{ path: "/chatroom", area: "chatroom", element: <ChatroomPage /> }],
  nav: [{
    section: "Operate", label: "Agent Chat", to: "/chatroom", area: "chatroom", icon: IconMessages, last: true,
    says: SUBTITLE,
    names: ["postChatEntry", "deleteChatThreads", "askAdrAgent", "decideInChat", "setChatAgents", "retryChatSetup", "compareChatInsights", "stopChatComparison"],
  }],
};
