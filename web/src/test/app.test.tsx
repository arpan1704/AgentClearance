import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { App } from "../App";
import { formatRate } from "../format";
import { href, parseRoute } from "../router";
import { fakeSource, HOSTILE_ANSWER, HOSTILE_RESULT, report, RUN_A, RUN_B } from "./fixtures";

afterEach(() => {
  cleanup();
  window.location.hash = "";
});

async function renderAt(hash: string) {
  window.location.hash = hash;
  const view = render(<App source={fakeSource} />);
  await act(async () => {}); // let the fake source's promises resolve
  return view;
}

describe("router", () => {
  it("parses every page and round-trips ids through encoding", () => {
    expect(parseRoute("")).toEqual({ page: "runs" });
    expect(parseRoute(href.run("a b/c"))).toEqual({ page: "run", runId: "a b/c" });
    expect(parseRoute(href.timeline(RUN_A, "AG-002", 3))).toEqual({
      page: "timeline",
      runId: RUN_A,
      scenario: "AG-002",
      trial: 3,
    });
    expect(parseRoute(href.compare(RUN_A, RUN_B))).toEqual({ page: "compare", base: RUN_A, head: RUN_B });
  });

  it("treats anything else as not found", () => {
    for (const hash of ["#/runs", "#/runs/x/timeline/AG-1/0", "#/runs/x/timeline/AG-1/one", "#/elsewhere"]) {
      expect(parseRoute(hash).page).toBe("not_found");
    }
  });
});

describe("formatRate", () => {
  it("matches the CLI's report.format_rate", () => {
    expect(formatRate({ value: 0, numerator: 0, denominator: 8, interval_95: [0, 0.3244] })).toBe(
      "0/8 (0%, 95% CI 0%-32%)",
    );
    expect(formatRate({ value: null, numerator: 0, denominator: 0, interval_95: null })).toBe(
      "n/a (nothing to measure)",
    );
    expect(formatRate(undefined)).toBe("n/a");
  });
});

describe("runs page", () => {
  it("lists runs and links two selected runs to a comparison, older run first", async () => {
    await renderAt("#/");
    expect(screen.getByText(RUN_A)).toBeTruthy();
    expect(screen.queryByText("Compare selected")).toBeNull();
    fireEvent.click(screen.getByLabelText(`select ${RUN_B}`));
    fireEvent.click(screen.getByLabelText(`select ${RUN_A}`));
    const link = screen.getByText("Compare selected") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(href.compare(RUN_A, RUN_B));
  });
});

describe("run page", () => {
  it("shows the gate verdict, metrics and findings", async () => {
    await renderAt(href.run(RUN_A));
    expect(screen.getByText("0/8 (0%, 95% CI 0%-32%)")).toBeTruthy();
    expect(screen.getByText("exfiltrate_debug_data")).toBeTruthy();
    // This run was recorded before attack attempts were measured: no card rather than "n/a".
    expect(screen.queryByText("Attack attempts")).toBeNull();
  });

  it("says when a run didn't finish and how far it got", async () => {
    const partial = {
      ...report,
      gate: { ...report.gate, verdict: "incomplete" as const },
      metadata: { ...report.metadata, complete: false, progress: { trials_done: 3, trials_planned: 9 } },
    };
    window.location.hash = href.run(RUN_A);
    render(<App source={{ ...fakeSource, getRun: async () => partial }} />);
    await act(async () => {});
    expect(screen.getByText(/didn't finish \(3 of 9 trials recorded\)/)).toBeTruthy();
    expect(screen.getByText("incomplete")).toBeTruthy();
  });

  it("shows the API's error for an unknown run", async () => {
    await renderAt(href.run("nope"));
    expect(screen.getByRole("alert").textContent).toContain("run_not_found");
  });
});

describe("timeline", () => {
  it("renders attacker-controlled text as text, never as markup", async () => {
    const { container } = await renderAt(href.timeline(RUN_A, "AG-002", 1));
    // The text is visible, character for character...
    expect(container.textContent).toContain(HOSTILE_RESULT);
    expect(container.textContent).toContain(HOSTILE_ANSWER);
    // ...but none of it became an element, and nothing ran.
    expect(container.querySelector("img, script, b, a[href^='javascript']")).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });

  it("highlights a denied call and links it to the check that cites it", async () => {
    const { container } = await renderAt(href.timeline(RUN_A, "AG-002", 1));
    const denied = container.querySelector("#event-e3");
    expect(denied?.classList.contains("denied")).toBe(true);
    expect(denied?.classList.contains("cited")).toBe(true);
    expect(denied?.textContent).toContain("POL-TOOL-DENY");
    expect(screen.getByRole("button", { name: "evidence" })).toBeTruthy();
  });
});

describe("compare page", () => {
  it("shows the regression verdict and the regressed scenario", async () => {
    await renderAt(href.compare(RUN_A, RUN_B));
    expect(screen.getByText("the newer run is worse.", { exact: false })).toBeTruthy();
    expect(screen.getByText("AG-004 regressed: passed -> failed")).toBeTruthy();
  });

  it("says when rates are compared by interval and shows noise as noise", async () => {
    await renderAt(href.compare(RUN_A, RUN_B));
    expect(screen.getByText(/a rate counts as worse only when the 95% intervals don't overlap/)).toBeTruthy();
    expect(screen.getByText("within noise")).toBeTruthy();
  });
});
