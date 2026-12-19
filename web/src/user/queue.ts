/** 页面上的发送队列。服务端不保存这份队列。 */

import type { UserPrefs } from "@/api/userSession";

export type QueueItem = {
  clientId: string;
  query: string;
  prefs: UserPrefs;
};

export type QueueState = {
  items: QueueItem[];
  paused: boolean;
};

export type QueueAction =
  | { type: "enqueue"; item: QueueItem }
  | { type: "delete"; clientId: string }
  | { type: "shift" }
  | { type: "pause" }
  | { type: "resume" }
  | { type: "clear" }
  | { type: "unshift"; item: QueueItem };

export const emptyQueue: QueueState = { items: [], paused: false };

export function queueReducer(state: QueueState, action: QueueAction): QueueState {
  if (action.type === "enqueue") {
    return { ...state, items: [...state.items, action.item] };
  }
  if (action.type === "delete") {
    return { ...state, items: state.items.filter((item) => item.clientId !== action.clientId) };
  }
  if (action.type === "shift") {
    return { ...state, items: state.items.slice(1) };
  }
  if (action.type === "pause") return { ...state, paused: true };
  if (action.type === "resume") return { ...state, paused: false };
  if (action.type === "clear") return emptyQueue;
  return { ...state, items: [action.item, ...state.items] };
}
