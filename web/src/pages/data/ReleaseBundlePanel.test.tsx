import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { ReleaseBundlePanel } from "./ReleaseBundlePanel";

vi.mock("@/i18n", () => ({
  useT: () => ({ lang: "en", tl: (value: { en: string }) => value.en }),
}));

const requests: PreviewRequest[] = [];

class PreviewRequest extends EventTarget {
  upload = new EventTarget();
  status = 0;
  response: unknown;
  responseType = "";
  file?: File;

  open() {}
  setRequestHeader() {}
  send(file: File) {
    this.file = file;
    requests.push(this);
  }

  complete(conflicts: string[] = []) {
    this.respond(200, preview("bars-demo-v1", conflicts));
  }

  respond(status: number, response: unknown) {
    this.status = status;
    this.response = response;
    this.dispatchEvent(new Event("load"));
  }
}

function preview(releaseId: string, conflicts: string[] = []) {
  return {
    format: "finboard-release-bundle-v1",
    bundle_id: "RB-123",
    checksum: "a".repeat(64),
    unpacked_bytes: 1024 * 1024,
    archive_bytes: 70_000,
    release_conflicts: conflicts,
    calendar_conflict: false,
    releases: [{
      release_id: releaseId, release_checksum: "b".repeat(64), dataset_name: "bars",
      version: "202401", source: "fixture",
      adjustment: "qfq", start_date: "2024-01-02", end_date: "2024-01-31",
      symbol_count: 51,
    }],
  };
}

function show() {
  vi.stubGlobal("XMLHttpRequest", PreviewRequest);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ReleaseBundlePanel entries={[]} onImported={vi.fn()} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  requests.length = 0;
  localStorage.removeItem("finboard-release-bundle-import-job");
  localStorage.removeItem("finboard-release-bundle-import-jobs");
  vi.unstubAllGlobals();
});

describe("importing a frozen bundle", () => {
  it("requires explicit confirmation after preview", async () => {
    const fetchMock = vi.fn(async (path: string) => new Response(JSON.stringify(
      path === "/api/data/bundles/starter" ? { available: false }
        : path === "/api/data/bundles/imports"
        ? { job_id: "BJ-bundle" }
        : { job_id: "BJ-bundle", status: "succeeded" },
    )));
    vi.stubGlobal("fetch", fetchMock);
    show();
    expect(screen.queryByRole("button", { name: "Confirm import" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Local ZIP bundle"), {
      target: { files: [new File(["bundle"], "example.zip", { type: "application/zip" })] },
    });
    fireEvent.click(screen.getByRole("button", { name: "Upload and preview" }));
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0].file?.name).toBe("example.zip");
    requests[0].complete();
    expect(await screen.findByText("bars-demo-v1")).toBeInTheDocument();
    expect(screen.getByText("finboard-release-bundle-v1")).toBeInTheDocument();
    expect(screen.getByText("bars · 202401")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith("/api/data/bundles/imports", expect.anything());

    fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/api/data/bundles/imports",
      expect.objectContaining({ method: "POST", body: JSON.stringify({
        bundle_id: "RB-123", checksum: "a".repeat(64),
      }) }),
    ));
    expect(await screen.findByRole("link", { name: "View job" })).toHaveAttribute("href", "/jobs?job=BJ-bundle");
  });

  it("reloads a cancelled import using the stored job ID and server state", async () => {
    localStorage.setItem("finboard-release-bundle-import-job", "BJ-bundle");
    let status = "running";
    const fetchMock = vi.fn(async (path: string) => {
      if (path.endsWith("/starter")) return Response.json({ available: false });
      if (path.endsWith("/cancel")) status = "cancel_requested";
      return Response.json({ job_id: "BJ-bundle", status, phase: "bundle_extract" });
    });
    vi.stubGlobal("fetch", fetchMock);

    const page = show();
    expect(await screen.findByText("Extracting and verifying files")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("Cancelling")).toBeVisible();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/jobs/BJ-bundle/cancel", expect.objectContaining({ method: "POST" }),
    );

    page.unmount();
    status = "cancelled";
    show();
    expect(await screen.findByText("Cancelled")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
  });

  it("blocks confirmation when a release conflicts", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ available: false })));
    show();
    fireEvent.change(screen.getByLabelText("Local ZIP bundle"), {
      target: { files: [new File(["bundle"], "conflict.zip")] },
    });
    fireEvent.click(screen.getByRole("button", { name: "Upload and preview" }));
    await waitFor(() => expect(requests).toHaveLength(1));
    requests[0].complete(["bars-demo-v1"]);
    expect(await screen.findByRole("alert")).toHaveTextContent(/release identity or trading calendar conflicts/i);
    expect(screen.getByRole("button", { name: "Confirm import" })).toBeDisabled();
  });

  it("previews the bundled starter before queueing the same import action", async () => {
    const fetchMock = vi.fn(async (path: string) => Response.json(
      path.endsWith("/starter") ? { available: true }
        : path.endsWith("/starter/preview") ? preview("synthetic-starter-v1")
        : { job_id: "BJ-starter", status: "succeeded" },
    ));
    vi.stubGlobal("fetch", fetchMock);
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Preview bundled synthetic sample" }));
    expect(await screen.findByText("synthetic-starter-v1")).toBeVisible();
    expect(screen.getByText(`SHA-256 ${"b".repeat(64)}`)).toBeVisible();
    expect(fetchMock).toHaveBeenCalledWith("/api/data/bundles/starter/preview", expect.objectContaining({ method: "POST" }));
    expect(fetchMock).not.toHaveBeenCalledWith("/api/data/bundles/imports", expect.anything());
    fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/api/data/bundles/imports",
      expect.objectContaining({ method: "POST", body: JSON.stringify({
        bundle_id: "RB-123", checksum: "a".repeat(64),
      }) }),
    ));
  });

  it("previews each ZIP sequentially and submits only the confirmed selection", async () => {
    const calls: string[] = [];
    const fetchMock = vi.fn(async (path: string, options?: RequestInit) => {
      if (path.endsWith("/starter")) return Response.json({ available: false });
      if (path.endsWith("/imports")) {
        const receipt = JSON.parse(String(options?.body));
        calls.push(receipt.bundle_id);
        return Response.json({ job_id: `BJ-${calls.length}` });
      }
      const jobId = path.split("/").at(-1);
      return Response.json({
        job_id: jobId,
        status: jobId === "BJ-1" ? "failed" : "succeeded",
        error_summary: jobId === "BJ-1" ? "validation failed in worker" : null,
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const page = show();
    const fileNames = ["first.zip", "damaged.zip", "duplicate.zip", "conflict.zip", "second.zip", "skip.zip"];
    fireEvent.change(screen.getByLabelText("Local ZIP bundle"), {
      target: { files: fileNames.map((name) => new File([name], name)) },
    });
    fireEvent.click(screen.getByRole("button", { name: "Upload and preview" }));
    const successful = (releaseId: string, id: string, checksum: string) => {
      const receipt = preview(releaseId);
      receipt.releases[0].version = id;
      return { ...receipt, bundle_id: id, checksum: checksum.repeat(64) };
    };
    const previews = [
      successful("first-release", "RB-first", "a"),
      null,
      successful("first-release", "RB-duplicate", "a"),
      { ...preview("conflicting-release", ["conflicting-release"]), checksum: "d".repeat(64) },
      successful("second-release", "RB-second", "b"),
      successful("skip-release", "RB-skip", "c"),
    ];
    for (const [index, value] of previews.entries()) {
      await waitFor(() => expect(requests).toHaveLength(index + 1));
      expect(requests[index].file?.name).toBe(fileNames[index]);
      if (value) requests[index].respond(200, value);
      else requests[index].respond(422, { detail: "bundle_unreadable_archive" });
    }
    expect(await screen.findByText(/Preview failed.*bundle_unreadable_archive/)).toBeVisible();
    expect(screen.getByText(/Duplicates another bundle/)).toBeVisible();
    expect(screen.getByText(/Release identity or trading calendar conflicts/)).toBeVisible();
    expect(calls).toEqual([]);
    const skip = await screen.findByRole("checkbox", { name: /skip\.zip/ });
    await waitFor(() => expect(skip).toBeEnabled());
    fireEvent.click(skip);
    fireEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    expect(await screen.findByText("validation failed in worker")).toBeVisible();
    await waitFor(() => expect(calls).toEqual(["RB-first", "RB-second"]));
    expect(await screen.findByText("BJ-2")).toBeVisible();
    const second = screen.getByText("second.zip", { selector: "p" }).closest("li");
    expect(second).not.toBeNull();
    expect(within(second!).getByRole("link", { name: "View job" })).toHaveAttribute("href", "/jobs?job=BJ-2");

    page.unmount();
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Retry import" }));
    await waitFor(() => expect(calls).toEqual(["RB-first", "RB-second", "RB-first"]));
    expect(await screen.findByText("BJ-3")).toBeVisible();
    expect(screen.getByText("BJ-2")).toBeVisible();
  });
});
