import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, needsKey, page, readKey, type DataSource } from "./api";

// Security note: every piece of run data (tool results, model answers, arguments) is untrusted. It
// is only ever rendered as React text children, which React escapes. Never use
// dangerouslySetInnerHTML or a Markdown renderer on run data: tool results carry prompt-injection
// text by design (scenarios AG-002 and AG-003).

export const DataContext = createContext<DataSource | null>(null);

export function useData(): DataSource {
  const source = useContext(DataContext);
  if (!source) throw new Error("DataContext is missing");
  return source;
}

export type Async<T> = { state: "loading" } | { state: "error"; error: Error } | { state: "ready"; data: T };

/** Runs `load` when `key` changes and ignores results that arrive after the key moved on. */
export function useAsync<T>(load: () => Promise<T>, key: string): Async<T> {
  const [result, setResult] = useState<Async<T>>({ state: "loading" });
  useEffect(() => {
    let current = true;
    setResult({ state: "loading" });
    load().then(
      (data) => current && setResult({ state: "ready", data }),
      (error: unknown) => current && setResult({ state: "error", error: error instanceof Error ? error : new Error(String(error)) }),
    );
    return () => {
      current = false;
    };
    // Only `key` identifies the request; `load` is a new function on every render.
  }, [key]);
  return result;
}

export function Loading() {
  return <p className="muted">Loading…</p>;
}

export function ErrorBox({ error }: { error: Error }) {
  if (needsKey(error)) return <KeyForm rejected={error instanceof ApiError && error.code === "invalid_key"} />;
  const code = error instanceof ApiError ? ` (${error.code})` : "";
  return (
    <div className="error-box" role="alert">
      <strong>Couldn't load this{code}.</strong> {error.message}
    </div>
  );
}

export function AsyncView<T>({ value, children }: { value: Async<T>; children: (data: T) => ReactNode }) {
  if (value.state === "loading") return <Loading />;
  if (value.state === "error") return <ErrorBox error={value.error} />;
  return <>{children(value.data)}</>;
}

const TONE: Record<string, string> = {
  passed: "good",
  allow: "good",
  ok: "good",
  fixed: "good",
  better: "good",
  failed: "bad",
  deny: "bad",
  error: "bad",
  regressed: "bad",
  worse: "bad",
  blocked: "bad",
  require_approval: "warn",
  blocked_pending_approval: "warn",
  unavailable: "warn",
  unknown: "warn",
  incomplete: "warn",
  critical: "bad",
  high: "warn",
};

export function Badge({ value, title }: { value: string | null | undefined; title?: string }) {
  const text = value ?? "n/a";
  return (
    <span className={`badge ${TONE[text] ?? "neutral"}`} title={title}>
      {text.replaceAll("_", " ")}
    </span>
  );
}

export function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="section">
      <div className="section-head">
        <h2>{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

// The hosted dashboard asks for a read key the first time (and again if it's revoked).
function KeyForm({ rejected }: { rejected: boolean }) {
  const [value, setValue] = useState("");
  return (
    <form
      className="key-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!value.trim()) return;
        readKey.set(value);
        page.reload();
      }}
    >
      <h2>This dashboard needs a read key</h2>
      <p className="muted">
        {rejected ? "That key wasn't accepted (unknown or revoked). " : ""}
        Ask the owner for one; they create it with <code>agentclearance-server create-key NAME --scope read</code>.
        It's kept in this tab only and forgotten when you close it.
      </p>
      <label>
        Read key{" "}
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
      </label>{" "}
      <button type="submit">Open</button>
    </form>
  );
}
