import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, ApiSource, chooseSource, StaticSource } from "../api";
import { App } from "../App";
import { fakeSource } from "./fixtures";

// A fetch that serves a fixed set of files and answers 404 (with an HTML body, like GitHub Pages)
// for anything else. Records every URL asked for.
function serve(files: Record<string, unknown>) {
  const asked: string[] = [];
  const fetchMock = vi.fn(async (url: string) => {
    asked.push(url);
    if (url in files) return new Response(JSON.stringify(files[url]), { status: 200 });
    return new Response("<!doctype html><h1>404</h1>", { status: 404, statusText: "Not Found" });
  });
  vi.stubGlobal("fetch", fetchMock);
  return asked;
}

afterEach(() => {
  vi.unstubAllGlobals();
  cleanup();
  window.location.hash = "";
});

describe("StaticSource", () => {
  it("reads every view from the file the export writes for it", async () => {
    const asked = serve({
      "api/v1/runs.json": { runs: [], next_cursor: null },
      "api/v1/runs/R1.json": { run_id: "R1" },
      "api/v1/runs/R1/events/AG-002/1.json": { events: [] },
      "api/v1/compare/R1..R2.json": { regressed: false },
    });
    const source = new StaticSource();
    await source.listRuns();
    await source.getRun("R1");
    await source.getEvents("R1", "AG-002", 1);
    await source.compare("R1", "R2");
    expect(asked).toEqual([
      "api/v1/runs.json",
      "api/v1/runs/R1.json",
      "api/v1/runs/R1/events/AG-002/1.json",
      "api/v1/compare/R1..R2.json",
    ]);
  });

  it("explains a missing file instead of showing a raw 404", async () => {
    serve({});
    const error = await new StaticSource().compare("R2", "R1").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("not_in_demo");
    expect((error as ApiError).message).toMatch(/demo export doesn't include this comparison/);
  });
});

describe("chooseSource", () => {
  it("uses the exported files when config.json says static", async () => {
    serve({ "config.json": { source: "static", generated_at: "2027-01-01T00:00:00+00:00" } });
    const { source, demo } = await chooseSource();
    expect(source).toBeInstanceOf(StaticSource);
    expect(demo?.generated_at).toBe("2027-01-01T00:00:00+00:00");
  });

  it("uses the live API when there is no config.json", async () => {
    serve({});
    const { source, demo } = await chooseSource();
    expect(source).toBeInstanceOf(ApiSource);
    expect(demo).toBeNull();
  });

  it("uses the live API when fetch itself fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect((await chooseSource()).source).toBeInstanceOf(ApiSource);
  });
});

describe("demo banner", () => {
  it("is shown only for an export, and links only to https", async () => {
    const { unmount } = render(<App source={fakeSource} />);
    expect(screen.queryByRole("note")).toBeNull();
    unmount();

    render(<App source={fakeSource} demo={{ generated_at: "2027-01-01T00:00:00+00:00", link: "javascript:alert(1)" }} />);
    expect(screen.getByRole("note").textContent).toMatch(/Public demo/);
    expect(screen.queryByRole("link", { name: /Source on GitHub/ })).toBeNull();
    cleanup();

    render(<App source={fakeSource} demo={{ link: "https://github.com/arpan1704/AgentClearance" }} />);
    const link = screen.getByRole("link", { name: /Source on GitHub/ });
    expect(link.getAttribute("href")).toBe("https://github.com/arpan1704/AgentClearance");
  });
});
