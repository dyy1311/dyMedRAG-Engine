/** 按地址打开一个用户。用户页只有一条顶栏；后门页单独留着调试条。 */

import { useCallback, useEffect, useState } from "react";
import { Link, Outlet, useNavigate, useParams, useRouterState } from "@tanstack/react-router";

import { setDebugApiBase } from "@/api/client";
import {
  asDemoUserId,
  fetchUserSession,
  loadUserSession,
  profileOf,
  setUserApiPrefix,
} from "@/api/userSession";
import { Button } from "@/components/ui/button";
import { ClientContext, ReportSession, type ClientPerson } from "@/user/clientContext";
import { profileLabel, text } from "@/user/copy";

declare module "@tanstack/react-router" {
  interface HistoryState {
    from?: "lab";
  }
}

async function openUser(userId: string): Promise<ClientPerson> {
  const response = await fetch("/home-api/account/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId }),
  });
  const payload: unknown = await response.json();
  if (!payload || typeof payload !== "object") throw new Error("响应不合法");
  const record = payload as Record<string, unknown>;
  if (!response.ok) throw new Error(typeof record.error === "string" ? record.error : "没有打开");
  return {
    user_id: String(record.user_id),
    display_name: String(record.display_name),
    audience: record.audience === "professional" ? "professional" : "public",
  };
}

async function requestLogout(userId: string, confirm: boolean) {
  const response = await fetch("/home-api/account/logout", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-MediRAG-User": userId },
    body: JSON.stringify({ confirm }),
  });
  const record: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (record && typeof record === "object" && "error" in record && typeof record.error === "string" && record.error.trim()) {
      throw new Error(record.error);
    }
    throw new Error("退出失败（HTTP " + response.status + "）");
  }
  if (!record || typeof record !== "object") throw new Error("退出失败，服务没有返回关闭结果");
  return {
    closed: "closed" in record && record.closed === true,
    needs_confirm: "needs_confirm" in record && record.needs_confirm === true,
  };
}

export function ClientFrame() {
  const { userId } = useParams({ strict: false }) as { userId: string };
  return <OpenedClient key={userId} userId={userId} />;
}

function OpenedClient({ userId }: { userId: string }) {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const [person, setPerson] = useState<ClientPerson | null>(null);
  const [error, setError] = useState("");
  const [pickedSession, setPickedSession] = useState("");
  const reportSession = useCallback((sessionId: string) => setPickedSession(sessionId), []);

  useEffect(() => {
    let cancelled = false;
    setUserApiPrefix("/home-api", userId);
    setDebugApiBase("/home-api", userId);
    void openUser(userId)
      .then((next) => {
        if (!cancelled) setPerson(next);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "没有打开");
      });
    return () => {
      cancelled = true;
      setUserApiPrefix("");
      setDebugApiBase("");
    };
  }, [userId]);

  if (!person) {
    return (
      <main className="mx-auto flex min-h-svh max-w-lg flex-col gap-3 px-4 py-8">
        <p className="text-sm">{error || "正在打开这个用户"}</p>
        {error ? (
          <Link to="/home" className="nav-link">
            回到登录
          </Link>
        ) : null}
      </main>
    );
  }

  const demo = asDemoUserId(person.user_id);
  const shownName = demo ? profileLabel("zh", profileOf(demo)) : person.display_name;
  const audienceLabel = person.audience === "professional" ? text("zh", "professorUser") : text("zh", "normalUser");
  const backdoor = pathname.includes("/lab") || pathname.includes("/debug");
  return (
    <ReportSession.Provider value={reportSession}>
      <div className="flex h-svh flex-col">
        {backdoor ? (
          <header className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
            <div>
              <h1 className="text-lg font-medium">dyMed</h1>
              <p className="text-sm text-muted-foreground">
                {shownName} — {audienceLabel}
              </p>
            </div>
            <SessionPick userId={userId} />
            <Link to="/home" className="nav-link">
              登录页
            </Link>
          </header>
        ) : (
          <ProductBar userId={userId} shownName={shownName} audienceLabel={audienceLabel} pickedSession={pickedSession} />
        )}
        <ClientContext.Provider value={person}>
          <div className="min-h-0 flex-1">
            <Outlet />
          </div>
        </ClientContext.Provider>
      </div>
    </ReportSession.Provider>
  );
}

function ProductBar({
  userId,
  shownName,
  audienceLabel,
  pickedSession,
}: {
  userId: string;
  shownName: string;
  audienceLabel: string;
  pickedSession: string;
}) {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const { sessionId: routeSession } = useParams({ strict: false }) as { sessionId?: string };
  const sessionId = routeSession || pickedSession;
  const onArchive = pathname.includes("/archive");
  const onPixel = pathname.includes("/pixel");
  const onChat = !onArchive && !onPixel;
  const [closing, setClosing] = useState(false);
  const [error, setError] = useState("");

  async function logoutUser() {
    setError("");
    setClosing(true);
    try {
      let record = await requestLogout(userId, false);
      if (record.needs_confirm) {
        if (!window.confirm(text("zh", "homeForceHint"))) return;
        record = await requestLogout(userId, true);
      }
      if (record.closed !== true) throw new Error("退出失败");
      window.location.assign("/home");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "退出失败");
    } finally {
      setClosing(false);
    }
  }

  return (
    <header className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b bg-background px-3 py-1 sm:h-14 sm:flex-nowrap sm:px-4">
      <div className="flex min-w-0 flex-1 items-baseline gap-3">
        <span className="text-base font-semibold tracking-tight">dyMed</span>
        <span className="truncate text-sm text-muted-foreground">
          {shownName} · {audienceLabel}
        </span>
      </div>
      <nav aria-label="功能" className="order-last flex w-full shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-lg bg-muted p-1 sm:order-none sm:w-auto">
        <Link
          to="/client/$userId"
          params={{ userId }}
          aria-current={onChat ? "page" : undefined}
          className={productItem(onChat)}
        >
          对话
        </Link>
        <Link
          to="/client/$userId/archive"
          params={{ userId }}
          aria-current={onArchive ? "page" : undefined}
          className={productItem(onArchive)}
        >
          健康档案
        </Link>
        {sessionId ? (
          <Link
            to="/client/$userId/pixel/$sessionId"
            params={{ userId, sessionId }}
            aria-current={onPixel ? "page" : undefined}
            className={productItem(onPixel)}
          >
            像素诊疗室
          </Link>
        ) : (
          <Link
            to="/client/$userId/pixel"
            params={{ userId }}
            aria-current={onPixel ? "page" : undefined}
            className={productItem(onPixel)}
          >
            像素诊疗室
          </Link>
        )}
      </nav>
      {error ? <span role="alert" className="text-sm text-destructive">{error}</span> : null}
      <Button type="button" variant="outline" disabled={closing} onClick={logoutUser}>
        退出
      </Button>
    </header>
  );
}

function productItem(current: boolean): string {
  return current
    ? "rounded-md bg-background px-3 py-1.5 text-sm font-medium text-foreground shadow-sm"
    : "rounded-md px-3 py-1.5 text-sm text-muted-foreground hover:text-foreground";
}

function SessionPick({ userId }: { userId: string }) {
  const params = useParams({ strict: false }) as { sessionId?: string };
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const navigate = useNavigate();
  const [rows, setRows] = useState<Array<{ session_id: string; title: string; active: boolean }>>([]);
  useEffect(() => {
    void fetchUserSession()
      .then((view) => setRows(view.sessions))
      .catch(() => setRows([]));
  }, [userId, params.sessionId, pathname]);
  const surface = pathname.includes("/debug")
    ? "debug"
    : pathname.includes("/pixel")
      ? "pixel"
      : pathname.includes("/lab")
        ? "lab"
        : "";
  if (!surface || rows.length === 0) return null;
  const current = params.sessionId || rows.find((row) => row.active)?.session_id || rows[0].session_id;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <label className="flex items-center gap-2">
        <span>这场会话</span>
        <select
          className="field-control"
          value={current}
          onChange={(event) => {
            const sessionId = event.target.value;
            void loadUserSession(sessionId).then(() => {
              void navigate({
                to: `/client/$userId/${surface}/$sessionId`,
                params: { userId, sessionId },
              });
            });
          }}
        >
          {rows.map((row) => (
            <option key={row.session_id} value={row.session_id}>
              {row.title}
            </option>
          ))}
        </select>
      </label>
      {surface === "lab" ? (
        <>
          <Link
            to="/client/$userId/pixel/$sessionId"
            params={{ userId, sessionId: current }}
            state={{ from: "lab" }}
            className="nav-link"
          >
            像素
          </Link>
          <Link to="/client/$userId/debug/$sessionId" params={{ userId, sessionId: current }} className="nav-link">
            监测
          </Link>
          <Link to="/client/$userId" params={{ userId }} className="nav-link">
            返回对话
          </Link>
        </>
      ) : surface === "debug" ? (
        <>
          <Link
            to={params.sessionId ? "/client/$userId/lab/$sessionId" : "/client/$userId/lab"}
            params={{ userId, sessionId: current }}
            className="nav-link"
          >
            回到后门
          </Link>
          <Link to="/client/$userId" params={{ userId }} className="nav-link">
            返回对话
          </Link>
        </>
      ) : (
        <Link to="/client/$userId" params={{ userId }} className="nav-link">
          返回对话
        </Link>
      )}
    </div>
  );
}
