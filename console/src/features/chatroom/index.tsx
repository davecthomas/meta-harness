import { IconMessages } from "@tabler/icons-react";
import type { Feature } from "../types";
import { ChatroomPage } from "./ChatroomPage";

export const feature: Feature = {
  routes: [{ path: "/chatroom", area: "chatroom", element: <ChatroomPage /> }],
  nav: [{
    section: "Operate", label: "Agent Chat", to: "/chatroom", area: "chatroom", icon: IconMessages, last: true,
    says: "Discuss repo decisions with your agents.",
    names: ["postChatEntry", "decideChatProposal", "setChatAgents", "retryChatSetup", "compareChatInsights", "stopChatComparison"],
  }],
};
