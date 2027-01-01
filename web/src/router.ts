import { useEffect, useState } from "react";

// A tiny hash router. Hash URLs (#/runs/<id>) need no server rewrites, so the same build works on
// localhost and on static hosting such as GitHub Pages.

export type Route =
  | { page: "runs" }
  | { page: "run"; runId: string }
  | { page: "timeline"; runId: string; scenario: string; trial: number }
  | { page: "compare"; base: string; head: string }
  | { page: "not_found"; path: string };

export function parseRoute(hash: string): Route {
  const path = hash.replace(/^#/, "") || "/";
  const parts = path.split("/").filter(Boolean).map(decodeURIComponent);
  if (parts.length === 0) return { page: "runs" };
  const [first, a, b, c, d, ...rest] = parts;
  if (rest.length === 0 && first === "runs" && a) {
    if (b === undefined) return { page: "run", runId: a };
    const trial = Number(d);
    if (b === "timeline" && c && Number.isInteger(trial) && trial >= 1) {
      return { page: "timeline", runId: a, scenario: c, trial };
    }
  }
  if (rest.length === 0 && first === "compare" && a && b && c === undefined) {
    return { page: "compare", base: a, head: b };
  }
  return { page: "not_found", path };
}

export const href = {
  runs: () => "#/",
  run: (runId: string) => `#/runs/${encodeURIComponent(runId)}`,
  timeline: (runId: string, scenario: string, trial: number) =>
    `#/runs/${encodeURIComponent(runId)}/timeline/${encodeURIComponent(scenario)}/${trial}`,
  compare: (base: string, head: string) => `#/compare/${encodeURIComponent(base)}/${encodeURIComponent(head)}`,
};

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  useEffect(() => {
    const update = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  return route;
}
