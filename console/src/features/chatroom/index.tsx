import { IconMessages } from "@tabler/icons-react";
import type { Feature } from "../types";
import { ChatroomPage } from "./ChatroomPage";
import { SUBTITLE } from "./subtitle";

export const feature: Feature = {
  routes: [{ path: "/chatroom", area: "chatroom", element: <ChatroomPage /> }],
  nav: [{
    section: "Operate", label: "Agent Chat", to: "/chatroom", area: "chatroom", icon: IconMessages, last: true,
    says: SUBTITLE,
    phrases: ["open agent chat", "talk to the agents", "show the chat room", "go to the agent chat"],
    names: ["postChatEntry", "deleteChatThreads", "askAdrAgent", "decideInChat", "setChatAgents", "retryChatSetup", "compareChatInsights", "stopChatComparison"],
  }],
};
