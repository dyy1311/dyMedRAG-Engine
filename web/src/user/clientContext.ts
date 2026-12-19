import { createContext, useContext, useEffect } from "react";

export type ClientPerson = {
  user_id: string;
  display_name: string;
  audience: "public" | "professional";
};

export const ClientContext = createContext<ClientPerson | null>(null);

export function useClientPerson(): ClientPerson {
  const person = useContext(ClientContext);
  if (!person) throw new Error("还没有打开这个用户");
  return person;
}

export function useClientProduct() {
  const person = useClientPerson();
  return {
    userId: person.user_id,
    displayName: person.display_name,
    audience: person.audience,
  };
}

export const ReportSession = createContext<(sessionId: string) => void>(() => undefined);

/** 对话页把当前选中的会话交给顶栏，像素链接跟着这场走。没有顶栏时什么都不做。 */
export function useReportClientSession(sessionId: string | undefined) {
  const report = useContext(ReportSession);
  useEffect(() => {
    if (sessionId) report(sessionId);
  }, [report, sessionId]);
}
