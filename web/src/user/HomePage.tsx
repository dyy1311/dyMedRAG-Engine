/** 本地登录壳上的名单和注册。进入后仍用原来的对话页，只是去掉疾病档案按钮。 */

import { useEffect, useState } from "react";
import { Link, Outlet, useNavigate } from "@tanstack/react-router";

import { setUserApiPrefix } from "@/api/userSession";
import { Button } from "@/components/ui/button";
import { text } from "@/user/copy";

export type HomePerson = {
  user_id: string;
  display_name: string;
  audience: "public" | "professional";
};

type ListedUser = HomePerson & { has_password: boolean };

async function account(path: string, body?: unknown): Promise<Record<string, unknown>> {
  const response = await fetch(`/home-api/account/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload: unknown = await response.json();
  if (!payload || typeof payload !== "object") throw new Error("响应不合法");
  const record = payload as Record<string, unknown>;
  if (!response.ok) throw new Error(typeof record.error === "string" ? record.error : "没有完成");
  return record;
}

export function HomeShell() {
  useEffect(() => {
    setUserApiPrefix("/home-api");
    return () => setUserApiPrefix("");
  }, []);
  return <Outlet />;
}

export function HomePage({ destination }: { destination?: "lab" | "debug" } = {}) {
  const navigate = useNavigate();
  const [users, setUsers] = useState<ListedUser[]>([]);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [audience, setAudience] = useState<"public" | "professional">("public");
  const [bundle, setBundle] = useState("");
  const [bundlePassphrase, setBundlePassphrase] = useState("");
  const [renamed, setRenamed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [target, setTarget] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [newPassword, setNewPassword] = useState("");
  const [clearPassword, setClearPassword] = useState(false);
  const [secret, setSecret] = useState("");
  const [importReady, setImportReady] = useState(false);
  const [issued, setIssued] = useState("");
  const [error, setError] = useState("");
  const [passwordFor, setPasswordFor] = useState("");
  const [loginPassword, setLoginPassword] = useState("");

  function showUsers(record: Record<string, unknown>) {
    if (!Array.isArray(record.users)) throw new Error("名单不合法");
    setUsers(record.users as ListedUser[]);
    setCreating(record.users.length === 0);
  }

  useEffect(() => {
    void account("users")
      .then(showUsers)
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "名单没有打开"));
  }, []);

  async function perform(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "没有完成");
    } finally {
      setBusy(false);
    }
  }

  function resetPreview() {
    setRenamed(false);
    setImportReady(false);
  }

  function manage(id: string, remove = false) {
    setTarget(id);
    setDeleting(remove);
    setClearPassword(false);
    setNewPassword("");
    setLoginPassword("");
    setSecret("");
    setError("");
  }

  async function applyChange() {
    const proof = { user_id: target, current: secret, passphrase: secret };
    if (deleting) {
      await account("delete", { ...proof, confirm: true });
      setIssued("");
    } else {
      if (!clearPassword && !newPassword) return;
      await account("password", { ...proof, new_password: clearPassword ? "" : newPassword });
    }
    manage("");
    showUsers(await account("users"));
  }

  async function submitRegister() {
    const record = await account("register", {
      display_name: name,
      audience,
      password,
      bundle,
      bundle_passphrase: bundlePassphrase,
      confirm: Boolean(bundle) && importReady,
    });
    resetPreview();
    if (record.created === false) {
      if (typeof record.display_name === "string") setName(record.display_name);
      if (record.opened === true) setImportReady(true);
      else setRenamed(true);
      return;
    }
    if (typeof record.passphrase === "string") setIssued(record.passphrase);
    setName("");
    setPassword("");
    setBundle("");
    setBundlePassphrase("");
    showUsers(await account("users"));
  }

  return (
    <main className="surface-page flex min-h-svh items-center justify-center px-4 py-10">
      <fieldset
        disabled={busy}
        aria-busy={busy}
        className="flex min-w-0 w-full max-w-md flex-col gap-6 border bg-card px-6 py-7"
      >
        <header className="flex flex-col gap-1">
          <h1 className="page-title text-2xl">dyMed</h1>
          <p className="text-sm text-muted-foreground">{text("zh", "homeTitle")}</p>
          {destination && (
            <p className="text-sm">
              登录后进入{destination === "lab" ? "调试页" : "监测页"}，或
              <Link className="nav-link" to={"/client/$userId/" + destination} params={{ userId: "demo_user_normal" }}>
                使用演示账号
              </Link>
            </p>
          )}
        </header>
        {issued ? (
          <p className="panel text-sm" role="status">
            {text("zh", "homePassphraseOnce")}
            <span className="mt-2 block break-all font-mono">{issued}</span>
          </p>
        ) : null}
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
        {users.length === 0 && !creating ? <p className="text-sm text-muted-foreground">{text("zh", "homeEmpty")}</p> : null}
        <ul className="flex flex-col gap-2">
          {users.map((item) => (
            <li key={item.user_id} className="panel flex flex-col gap-2">
              <p className="text-sm">
                {item.display_name} —{" "}
                {item.audience === "professional" ? text("zh", "professorUser") : text("zh", "normalUser")}
              </p>
              {item.has_password ? (
                <input
                  className="field-control"
                  type="password"
                  aria-label={text("zh", "homePassword")}
                  value={passwordFor === item.user_id ? loginPassword : ""}
                  onChange={(event) => {
                    setPasswordFor(item.user_id);
                    setLoginPassword(event.target.value);
                  }}
                />
              ) : null}
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  onClick={() => {
                    void perform(async () => {
                      const record = await account("login", {
                        user_id: item.user_id,
                        password: item.has_password && passwordFor === item.user_id ? loginPassword : "",
                      });
                      void navigate({
                        to: destination ? "/client/$userId/" + destination : "/client/$userId",
                        params: { userId: String(record.user_id || item.user_id) },
                      });
                    });
                  }}
                >
                  {text("zh", "homeEnter")}
                </Button>
                <Button type="button" variant="outline" onClick={() => manage(item.user_id)}>
                  管理密码
                </Button>
                <Button type="button" variant="outline" onClick={() => manage(item.user_id, true)}>
                  {text("zh", "homeDelete")}
                </Button>
              </div>
              {target === item.user_id ? (
                <div className="flex flex-col gap-2 text-sm">
                  {deleting ? (
                    <p>删除 {item.display_name} 的账号、会话和健康档案？此操作无法撤销。</p>
                  ) : (
                    <p>设置 {item.display_name} 的登录密码</p>
                  )}
                  {item.has_password ? (
                    <input
                      type="password"
                      className="field-control"
                      aria-label="当前密码或口令"
                      placeholder="当前密码或口令"
                      value={secret}
                      onChange={(event) => setSecret(event.target.value)}
                    />
                  ) : null}
                  {!deleting && (
                    <>
                      {!clearPassword && (
                        <input
                          className="field-control"
                          type="password"
                          autoComplete="new-password"
                          aria-label="新密码"
                          placeholder="新密码"
                          value={newPassword}
                          onChange={(event) => setNewPassword(event.target.value)}
                        />
                      )}
                      {item.has_password && (
                        <label>
                          <input
                            type="checkbox"
                            checked={clearPassword}
                            onChange={(event) => setClearPassword(event.target.checked)}
                          />
                          去掉密码，之后选择名字就能进入
                        </label>
                      )}
                    </>
                  )}
                  <div className="flex gap-2">
                    <Button type="button" variant="outline" onClick={() => manage("")}>
                      取消
                    </Button>
                    <Button
                      type="button"
                      disabled={(item.has_password && !secret) || (!deleting && !clearPassword && !newPassword)}
                      onClick={() => void perform(applyChange)}
                    >
                      {deleting ? "确认删除" : clearPassword ? "确认去掉密码" : "保存密码"}
                    </Button>
                  </div>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
        {creating ? (
          <form
            className="panel flex flex-col gap-3"
            onChange={resetPreview}
            onSubmit={(event) => {
              event.preventDefault();
              void perform(submitRegister);
            }}
          >
            <label className="flex flex-col gap-1 text-sm">
              <span>{text("zh", "homeName")}</span>
              <input className="field-control" value={name} onChange={(event) => setName(event.target.value)} />
            </label>
            {renamed ? <p className="text-sm">已有同名账号。可以修改建议名，或再次提交使用此名称。</p> : null}
            <label className="flex flex-col gap-1 text-sm">
              <span>
                {text("zh", "homePassword")}（{text("zh", "homePasswordOptional")}）
              </span>
              <input
                className="field-control"
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span>{text("zh", "homeAudience")}</span>
              <select
                className="field-control"
                value={audience}
                onChange={(event) => setAudience(event.target.value === "professional" ? "professional" : "public")}
              >
                <option value="public">{text("zh", "normalUser")}</option>
                <option value="professional">{text("zh", "professorUser")}</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span>导出文件名（可以不填）</span>
              <input className="field-control" value={bundle} onChange={(event) => setBundle(event.target.value)} />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span>旧口令</span>
              <input
                className="field-control"
                type="password"
                value={bundlePassphrase}
                onChange={(event) => setBundlePassphrase(event.target.value)}
              />
            </label>
            {importReady ? (
              <p role="status" className="break-all text-sm">
                封包可以打开。再按建立将导入 {bundle}，成功后会删除这份导出文件。
              </p>
            ) : null}
            <Button type="submit">{text("zh", "homeCreate")}</Button>
          </form>
        ) : (
          <Button type="button" variant="outline" onClick={() => setCreating(true)}>
            {text("zh", "homeAdd")}
          </Button>
        )}
      </fieldset>
    </main>
  );
}
