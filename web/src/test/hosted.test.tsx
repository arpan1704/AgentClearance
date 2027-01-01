import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, ApiSource, page, readKey } from "../api";
import { App } from "../App";
import { ErrorBox } from "../ui";
import { fakeSource, report, RUN_A } from "./fixtures";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  sessionStorage.clear();
  cleanup();
  window.location.hash = "";
});

function recordFetch() {
  const calls: { url: string; headers: Record<string, string> }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, headers: (init?.headers ?? {}) as Record<string, string> });
      return new Response(JSON.stringify({ runs: [], next_cursor: null }), { status: 200 });
    }),
  );
  return calls;
}

describe("read key", () => {
  it("is sent as a bearer token once stored, and never otherwise", async () => {
    const calls = recordFetch();
    await new ApiSource().listRuns();
    expect(calls[0]?.headers["Authorization"]).toBeUndefined();
    readKey.set("  acl_secret  ");
    await new ApiSource().listRuns();
    expect(calls[1]?.headers["Authorization"]).toBe("Bearer acl_secret");
    expect(calls[1]?.url).not.toContain("acl_secret"); // never in a URL
  });

  it("is asked for when the API says so, then stored for this tab", () => {
    const reload = vi.spyOn(page, "reload").mockImplementation(() => {});
    render(<ErrorBox error={new ApiError(401, "auth_required", "send a read key")} />);
    fireEvent.change(screen.getByLabelText(/Read key/), { target: { value: "acl_abc" } });
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(sessionStorage.getItem("agentclearance.readKey")).toBe("acl_abc");
    expect(reload).toHaveBeenCalledOnce();
  });

  it("says when a stored key was rejected, and shows other errors as errors", () => {
    render(<ErrorBox error={new ApiError(401, "invalid_key", "unknown or revoked key")} />);
    expect(screen.getByText(/wasn't accepted/)).toBeTruthy();
    cleanup();
    render(<ErrorBox error={new ApiError(404, "run_not_found", "no run")} />);
    expect(screen.queryByLabelText(/Read key/)).toBeNull();
    expect(screen.getByRole("alert").textContent).toMatch(/run_not_found/);
  });

  it("can be forgotten from the top bar", () => {
    const reload = vi.spyOn(page, "reload").mockImplementation(() => {});
    render(<App source={fakeSource} />);
    expect(screen.queryByRole("button", { name: "Forget key" })).toBeNull();
    cleanup();
    readKey.set("acl_abc");
    render(<App source={fakeSource} />);
    fireEvent.click(screen.getByRole("button", { name: "Forget key" }));
    expect(readKey.get()).toBeNull();
    expect(reload).toHaveBeenCalledOnce();
  });
});

describe("uploaded runs", () => {
  it("are marked when their text wasn't uploaded", async () => {
    const uploaded = { ...report, metadata: { ...report.metadata, upload: { content_level: "metadata" as const, uploaded_at: null } } };
    window.location.hash = `#/runs/${RUN_A}`;
    render(<App source={{ ...fakeSource, getRun: async () => uploaded }} />);
    expect(await screen.findByText("content omitted")).toBeTruthy();
  });
});
