import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  Outlet,
  redirect,
  RouterProvider,
} from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { currentLogin } from "./api/userSession";
import { HomePage, HomeShell } from "./user/HomePage";
import "./index.css";

const rootRoute = createRootRoute({
  component: () => <Outlet />,
});

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: () => {
    throw redirect({ to: "/home" });
  },
});

function debugEntry(target: "lab" | "debug") {
  return createRoute({
    getParentRoute: () => rootRoute,
    path: "/" + target,
    beforeLoad: async () => {
      const userId = await currentLogin();
      if (userId) throw redirect({ to: "/client/$userId/" + target, params: { userId }, replace: true });
    },
    component: () => <HomePage destination={target} />,
    errorComponent: () => (
      <main className="surface-page p-6">
        <p role="alert">无法确认当前账号，请检查登录服务后刷新。</p>
        <a className="nav-link" href="/home">返回登录页</a>
      </main>
    ),
  });
}

const legacyPixelRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/pixel",
  beforeLoad: () => {
    throw redirect({ to: "/home" });
  },
});

const legacyArchiveRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/archive",
  beforeLoad: () => {
    throw redirect({ to: "/home" });
  },
});

const homeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/home",
  component: HomeShell,
});

const homeIndexRoute = createRoute({
  getParentRoute: () => homeRoute,
  path: "/",
  component: HomePage,
});

const homeTree = homeRoute.addChildren([homeIndexRoute]);

const ClientLab = lazyRouteComponent(() => import("./UserChat"), "ClientLab");
const ClientPixel = lazyRouteComponent(() => import("./user/PixelVisit"), "ClientPixel");
const ClientDebug = lazyRouteComponent(() => import("./Console"), "ClientDebug");

const clientRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/client/$userId",
  component: lazyRouteComponent(() => import("./user/ClientFrame"), "ClientFrame"),
});

const clientIndexRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "/",
  component: lazyRouteComponent(() => import("./UserChat"), "ClientChat"),
});

const clientArchiveRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "archive",
  component: lazyRouteComponent(() => import("./user/ArchivePage"), "ClientArchive"),
});

const clientPixelRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "pixel",
  component: ClientPixel,
});

const clientPixelSessionRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "pixel/$sessionId",
  component: ClientPixel,
});

const clientLabRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "lab",
  component: ClientLab,
});

const clientLabSessionRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "lab/$sessionId",
  component: ClientLab,
});

const clientDebugRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "debug",
  component: ClientDebug,
});

const clientDebugSessionRoute = createRoute({
  getParentRoute: () => clientRoute,
  path: "debug/$sessionId",
  component: ClientDebug,
});

const clientTree = clientRoute.addChildren([
  clientIndexRoute,
  clientArchiveRoute,
  clientPixelRoute,
  clientPixelSessionRoute,
  clientLabRoute,
  clientLabSessionRoute,
  clientDebugRoute,
  clientDebugSessionRoute,
]);

const routeTree = rootRoute.addChildren([
  indexRoute,
  debugEntry("lab"),
  debugEntry("debug"),
  legacyPixelRoute,
  legacyArchiveRoute,
  homeTree,
  clientTree,
]);
const router = createRouter({ routeTree });

const root = document.getElementById("root");
if (!root) throw new Error("页面缺少 root");

createRoot(root).render(
  <StrictMode>
    <RouterProvider router={router} />
  </StrictMode>,
);
