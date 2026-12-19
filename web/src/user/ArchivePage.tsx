/** 固定健康档案页。字段和追踪预览跟临时档案同一份名单，写入的是当前用户的密文档案。 */

import { useEffect, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";

import {
  clearHealthArchive,
  exportHealthArchive,
  exportLocalArchive,
  fetchUserSession,
  setUserApiPrefix,
  importHealthArchive,
  importLocalArchive,
  listLocalExports,
  loadHealthArchive,
  loadHealthLog,
  saveHealthArchive,
  type AnswerLang,
  type HealthBundle,
  type HealthForm,
  type HealthLogRow,
} from "@/api/userSession";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { text } from "@/user/copy";
import {
  draftForArchive,
  draftToCustom,
  formFields,
  useOpenTrackers,
  writeDraftField,
  type FieldSpec,
  type ProfileDraft,
} from "@/user/patientForm";
import { TimezoneField } from "@/user/TimezoneField";

const groupTitle: Record<FieldSpec["group"], { zh: string; en: string }> = {
  identity: { zh: "身份", en: "Identity" },
  pe: { zh: "体征", en: "Exam" },
  history: { zh: "病史", en: "History" },
  current: { zh: "近期情况", en: "Recent" },
  investigations: { zh: "检查", en: "Tests" },
  trackers: { zh: "追踪", en: "Trackers" },
};

function messageOf(reason: unknown): string {
  return reason instanceof Error ? reason.message : "档案没有打开";
}

function readBundle(raw: string): HealthBundle {
  const parsed: unknown = JSON.parse(raw);
  if (!parsed || typeof parsed !== "object") throw new Error("导出包不合法");
  const record = parsed as Record<string, unknown>;
  if (typeof record.health !== "string" || typeof record.log !== "string" || typeof record.hmac !== "string") {
    throw new Error("导出包不合法");
  }
  return { health: record.health, log: record.log, hmac: record.hmac };
}

export function ClientArchive() {
  return <ArchivePage product />;
}

export function ArchivePage({ product = false }: { product?: boolean }) {
  const [lang, setLang] = useState<AnswerLang>("zh");
  const [form, setForm] = useState<HealthForm | null>(null);
  const [rows, setRows] = useState<HealthLogRow[] | null>(null);
  const [logError, setLogError] = useState("");
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [editorKey, setEditorKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setUserApiPrefix(product ? "/home-api" : "");
    void fetchUserSession()
      .then((view) => {
        if (!cancelled) setLang(view.prefs.answer_lang);
      })
      .catch(() => {
        if (!cancelled) setLang("zh");
      });
    void loadHealthArchive()
      .then((next) => {
        if (cancelled) return;
        setForm(next);
        setError("");
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(messageOf(reason));
      });
    void loadHealthLog()
      .then((next) => {
        if (cancelled) return;
        setRows(next);
        setLogError("");
      })
      .catch((reason: unknown) => {
        if (!cancelled) setLogError(messageOf(reason));
      });
    return () => {
      cancelled = true;
    };
  }, [product]);

  function showOk(message: string) {
    setNote(message);
    setError("");
  }

  function refreshLog() {
    void loadHealthLog()
      .then((next) => {
        setRows(next);
        setLogError("");
      })
      .catch((reason: unknown) => {
        setLogError(messageOf(reason));
      });
  }

  function accept(next: HealthForm, message: string) {
    setForm(next);
    showOk(message);
    setEditorKey((value) => value + 1);
    refreshLog();
  }

  function reloadFromDisk(next: HealthForm, message: string) {
    setForm(next);
    setNote("");
    setError(message);
    setEditorKey((value) => value + 1);
    refreshLog();
  }

  return (
    <div className={`surface-page mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6 ${product ? "h-full overflow-y-auto" : "min-h-svh"}`}>
      <header className="flex items-center justify-between gap-3">
        <h1 className="page-title text-lg">{text(lang, "healthArchive")}</h1>
        {product ? null : (
          <Link to="/home" className="nav-link">
            {text(lang, "backChat")}
          </Link>
        )}
      </header>
      {error && !form ? (
        <p role="status" aria-live="polite" className="rounded-md border border-destructive px-3 py-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}
      {form ? (
        <>
          <ArchiveEditor
            key={editorKey}
            lang={lang}
            form={form}
            note={note}
            error={error}
            onAccept={accept}
            onReload={reloadFromDisk}
            onOk={showOk}
            onError={(next) => {
              setNote("");
              setError(next);
            }}
            product={product}
          />
          <ArchiveLog lang={lang} rows={rows} error={logError} />
        </>
      ) : null}
    </div>
  );
}

const staleArchive = "档案已在别处更新，请重新载入";

async function discardIfStale(
  reason: unknown,
  onReload: (next: HealthForm, message: string) => void,
  onError: (message: string) => void,
) {
  const message = messageOf(reason);
  if (message !== staleArchive) {
    onError(message);
    return;
  }
  try {
    onReload(await loadHealthArchive(), message);
  } catch (reloadReason) {
    onError(messageOf(reloadReason));
  }
}

function ArchiveEditor({
  lang,
  form,
  note,
  error,
  onAccept,
  onReload,
  onOk,
  onError,
  product,
}: {
  lang: AnswerLang;
  form: HealthForm;
  note: string;
  error: string;
  onAccept: (next: HealthForm, message: string) => void;
  onReload: (next: HealthForm, message: string) => void;
  onOk: (message: string) => void;
  onError: (message: string) => void;
  product: boolean;
}) {
  const [draft, setDraft] = useState<ProfileDraft>(() => draftForArchive(form.patient));
  const [exportPhrase, setExportPhrase] = useState("");
  const [importPhrase, setImportPhrase] = useState("");
  const [importFile, setImportFile] = useState<File | null>(null);
  const [exportNames, setExportNames] = useState<string[]>([]);
  const [chosenExport, setChosenExport] = useState("");
  const [bundleReady, setBundleReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const preview = useOpenTrackers(draft, true, form.keys);
  const fields = formFields(preview.keys);
  const status = error || note || preview.error;
  const failed = Boolean(error || (!note && preview.error));
  const statusRef = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    if (!status) return;
    statusRef.current?.scrollIntoView({ block: "nearest" });
  }, [status]);

  useEffect(() => {
    if (!product) return;
    void listLocalExports().then(setExportNames).catch(() => setExportNames([]));
  }, [product]);

  function setField(key: string, value: string) {
    setDraft((prev) => writeDraftField(prev, key, value));
  }

  async function save() {
    const custom = draftToCustom(draft, preview.keys);
    setBusy(true);
    try {
      onAccept(await saveHealthArchive(custom, form.revision), text(lang, "archiveSaved"));
    } catch (reason) {
      await discardIfStale(reason, onReload, onError);
    } finally {
      setBusy(false);
    }
  }

  async function clearArchive() {
    if (!window.confirm(text(lang, "clearArchive"))) return;
    setBusy(true);
    try {
      onAccept(await clearHealthArchive(form.revision), text(lang, "archiveCleared"));
    } catch (reason) {
      await discardIfStale(reason, onReload, onError);
    } finally {
      setBusy(false);
    }
  }

  async function exportArchive() {
    setBusy(true);
    try {
      if (product) {
        const filename = await exportLocalArchive(exportPhrase);
        setExportNames((prev) => [filename, ...prev.filter((item) => item !== filename)]);
        onOk(filename);
        return;
      }
      const bundle = await exportHealthArchive(exportPhrase);
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "health-archive.json";
      link.click();
      URL.revokeObjectURL(url);
      onOk(text(lang, "archiveExported"));
    } catch (reason) {
      onError(messageOf(reason));
    } finally {
      setBusy(false);
    }
  }

  async function importArchive() {
    if (product) {
      if (!chosenExport) {
        onError("导出包不合法");
        return;
      }
      setBusy(true);
      try {
        if (!bundleReady) {
          const opened = await importLocalArchive(chosenExport, importPhrase, false);
          if (!opened.opened) throw new Error("导出文件打不开");
          setBundleReady(true);
          onOk("封包可以打开。确认后才会覆盖当前档案。");
          return;
        }
        if (!window.confirm(`导入 ${chosenExport} 会覆盖当前档案和变更记录，成功后删除该文件。会话保留。确认导入？`)) return;
        await importLocalArchive(chosenExport, importPhrase, true);
        onAccept(await loadHealthArchive(), text(lang, "archiveImported"));
        setExportNames((prev) => prev.filter((item) => item !== chosenExport));
        setChosenExport("");
        setBundleReady(false);
      } catch (reason) {
        onError(messageOf(reason));
      } finally {
        setBusy(false);
      }
      return;
    }
    if (!importFile) {
      onError("导出包不合法");
      return;
    }
    setBusy(true);
    try {
      const bundle = readBundle(await importFile.text());
      onAccept(await importHealthArchive(bundle, importPhrase), text(lang, "archiveImported"));
    } catch (reason) {
      onError(messageOf(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!preview.error) void save();
      }}
    >
      <fieldset className="flex min-w-0 flex-col gap-4" disabled={busy} aria-busy={busy}>
        {fields.map((field, index) => {
          const heading = field.group !== fields[index - 1]?.group;
          const long = field.group !== "identity" && field.group !== "pe";
          const label = lang === "en" ? field.en : field.zh;
          return (
            <div key={field.key} className="flex flex-col gap-1">
              {heading ? <h2 className="pt-4 text-sm font-semibold text-primary">{groupTitle[field.group][lang]}</h2> : null}
              <label className="flex flex-col gap-1 text-sm">
                <span>{label}</span>
                {field.key === "timezone" ? (
                  <TimezoneField
                    className="field-control"
                    value={draft.timezone ?? ""}
                    onChange={(zone) => setField("timezone", zone)}
                  />
                ) : long ? (
                  <Textarea value={draft[field.key] ?? ""} onChange={(event) => setField(field.key, event.target.value)} />
                ) : (
                  <input
                    className="field-control"
                    value={draft[field.key] ?? ""}
                    onChange={(event) => setField(field.key, event.target.value)}
                  />
                )}
              </label>
            </div>
          );
        })}
        {status ? (
          <p
            ref={statusRef}
            role="status"
            aria-live="polite"
            className={
              failed
                ? "rounded-md border border-destructive px-3 py-2 text-sm text-destructive"
                : "panel text-sm"
            }
          >
            {status}
          </p>
        ) : null}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={busy || Boolean(preview.error)}>
            {text(lang, "saveArchive")}
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => void clearArchive()}>
            {text(lang, "clearArchive")}
          </Button>
        </div>
        <div className="panel flex flex-col gap-2">
          <label className="flex flex-col gap-1 text-sm">
            <span>{text(lang, "passphrase")}</span>
            <input
              className="field-control"
              type="password"
              value={exportPhrase}
              autoComplete="new-password"
              onChange={(event) => setExportPhrase(event.target.value)}
            />
          </label>
          <Button type="button" variant="outline" disabled={busy} onClick={() => void exportArchive()}>
            {text(lang, "exportArchive")}
          </Button>
        </div>
        <div className="panel flex flex-col gap-2">
          <label className="flex flex-col gap-1 text-sm">
            <span>{text(lang, "passphrase")}</span>
            <input
              className="field-control"
              type="password"
              value={importPhrase}
              autoComplete="new-password"
              onChange={(event) => {
                setImportPhrase(event.target.value);
                setBundleReady(false);
              }}
            />
          </label>
          {product ? (
            <select
              className="field-control"
              value={chosenExport}
              onChange={(event) => {
                setChosenExport(event.target.value);
                setBundleReady(false);
              }}
            >
              <option value="">选择导出文件</option>
              {exportNames.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          ) : (
            <input
              type="file"
              accept="application/json"
              onChange={(event) => setImportFile(event.target.files?.[0] ?? null)}
            />
          )}
          <Button type="button" variant="outline" disabled={busy} onClick={() => void importArchive()}>
            {text(lang, "importArchive")}
          </Button>
        </div>
      </fieldset>
    </form>
  );
}

function logSource(lang: AnswerLang, source: HealthLogRow["source"]): string {
  if (source === "dialog") return text(lang, "logDialog");
  if (source === "form") return text(lang, "logForm");
  return text(lang, "logClear");
}

function ArchiveLog({
  lang,
  rows,
  error,
}: {
  lang: AnswerLang;
  rows: HealthLogRow[] | null;
  error: string;
}) {
  const listed = rows ? [...rows].reverse() : [];
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-sm font-medium">{text(lang, "logTitle")}</h2>
      {error ? (
        <p role="status" className="rounded-md border border-destructive px-3 py-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}
      {rows && listed.length === 0 ? <p className="text-sm text-muted-foreground">{text(lang, "logEmpty")}</p> : null}
      {listed.map((row, index) => (
        <article key={`${row.at}-${row.label}-${index}`} className="panel flex flex-col gap-1 text-sm">
          <p>
            {row.at} · {logSource(lang, row.source)} · {row.label}
            {row.dialog_id ? ` · ${row.dialog_id}` : ""}
          </p>
          <p className="whitespace-pre-wrap text-muted-foreground">
            {text(lang, "archiveBefore")} {row.before || "—"}
          </p>
          <p className="whitespace-pre-wrap">
            {text(lang, "archiveAfter")} {row.after || "—"}
          </p>
        </article>
      ))}
    </section>
  );
}
