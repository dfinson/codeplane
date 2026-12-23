import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchArtifacts, fetchArtifactText } from "../../api/client";
import { useStore } from "../../store";
import ArtifactViewer, { ArtifactPreview } from "../ArtifactViewer";

vi.mock("../../api/client", () => ({
  fetchArtifacts: vi.fn(),
  fetchArtifactText: vi.fn(),
  downloadArtifactUrl: vi.fn(),
  inlineArtifactUrl: vi.fn((id: string) => `/api/artifacts/${id}?inline=true`),
}));

beforeEach(() => {
  vi.mocked(fetchArtifacts).mockReset();
  vi.mocked(fetchArtifactText).mockReset();
  useStore.setState({
    jobs: {},
    artifactVersions: {},
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ArtifactViewer", () => {
  it("does not show a collection spinner or success claim for observation-only history", async () => {
    vi.mocked(fetchArtifacts).mockResolvedValue({ items: [], collectionStatus: "not_applicable" });
    render(<ArtifactViewer jobId="observation" />);
    expect(await screen.findByText("This is observation history, not an executed workspace session.")).toBeInTheDocument();
    expect(screen.queryByText("Collecting artifacts…")).not.toBeInTheDocument();
  });

  it("surfaces durable collection failures when no artifacts were produced", async () => {
    vi.mocked(fetchArtifacts).mockResolvedValue({
      items: [],
      collectionStatus: "failed",
      collectionError: "OSError: workspace disappeared",
      collectionUpdatedAt: "2026-08-02T20:00:00Z",
    });

    render(<ArtifactViewer jobId="job-1" />);

    expect(await screen.findByText("Artifact collection failed")).toBeInTheDocument();
    expect(screen.getByText("OSError: workspace disappeared")).toBeInTheDocument();
  });

  it("refetches after artifacts.updated increments the job version", async () => {
    vi.mocked(fetchArtifacts).mockResolvedValue({
      items: [],
      collectionStatus: "completed",
      collectionError: null,
      collectionUpdatedAt: "2026-08-02T20:00:00Z",
    });

    render(<ArtifactViewer jobId="job-1" />);
    await waitFor(() => expect(fetchArtifacts).toHaveBeenCalledTimes(1));

    act(() => {
      useStore.setState({ artifactVersions: { "job-1": 1 } });
    });

    await waitFor(() => expect(fetchArtifacts).toHaveBeenCalledTimes(2));
    expect(screen.getByText("No artifacts collected")).toBeInTheDocument();
  });

  it("returns focus to the clicked opener even when the click did not focus it", async () => {
    vi.mocked(fetchArtifacts).mockResolvedValue({
      items: [{
        id: "r1", jobId: "job-1", name: "r.html", type: "document", mimeType: "text/html",
        sizeBytes: 10, phase: "execution", createdAt: "2026-08-02T20:00:00Z",
      }],
      collectionStatus: "completed",
      collectionError: null,
      collectionUpdatedAt: "2026-08-02T20:00:00Z",
    } as never);

    render(<ArtifactViewer jobId="job-1" />);
    // The row's tooltip measures itself when focus returns to the opener.
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
    const group = await screen.findByRole("button", { name: /Agent Files/ });
    fireEvent.click(group);
    const opener = screen.getByRole("button", { name: "Open r.html" });
    // Safari does not focus a button on pointer click, so focus stays elsewhere.
    group.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole("dialog");
    fireEvent.keyDown(dialog, { key: "Escape" });

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() => expect(opener).toHaveFocus());
  });
});

describe("ArtifactPreview", () => {
  it("renders HTML from the server-sandboxed inline URL with scripts confined to the frame", () => {
    render(<ArtifactPreview artifact={{ id: "h1", name: "spec.html", mimeType: "text/html" }} />);
    const frame = screen.getByTitle("spec.html preview");
    expect(frame).toHaveAttribute("src", "/api/artifacts/h1?inline=true");
    expect(frame).toHaveAttribute("sandbox", "allow-scripts");
    expect(frame).not.toHaveAttribute("srcdoc");
    expect(fetchArtifactText).not.toHaveBeenCalled();
  });

  it("fetches HTML text only when Source is opened", async () => {
    vi.mocked(fetchArtifactText).mockResolvedValue("<h1>Spec</h1>");
    render(<ArtifactPreview artifact={{ id: "h1", name: "spec.html", mimeType: "text/html", sizeBytes: 13 }} />);
    expect(fetchArtifactText).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Source" }));
    await waitFor(() => expect(fetchArtifactText).toHaveBeenCalledWith("h1", 512 * 1024));
  });

  it("shows the download fallback when HTML without a size reads past the cap", async () => {
    vi.mocked(fetchArtifactText).mockResolvedValue(null);
    render(<ArtifactPreview artifact={{ id: "h3", name: "nosize.html", mimeType: "text/html" }} />);
    fireEvent.click(screen.getByRole("button", { name: "Source" }));
    expect(await screen.findByText(/The source is too large to show here/)).toBeInTheDocument();
    expect(fetchArtifactText).toHaveBeenCalledTimes(1);
  });

  it("shows the download fallback when markdown without a size reads past the cap", async () => {
    vi.mocked(fetchArtifactText).mockResolvedValue(null);
    render(<ArtifactPreview artifact={{ id: "m1", name: "notes.md", mimeType: "text/markdown" }} />);
    expect(await screen.findByText(/The file is too large to show here/)).toBeInTheDocument();
  });

  it("does not download oversized HTML source into the page", () => {
    render(
      <ArtifactPreview artifact={{ id: "h2", name: "big.html", mimeType: "text/html", sizeBytes: 5 * 1024 * 1024 }} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Source" }));
    expect(screen.getByText(/The source is too large to show here/)).toBeInTheDocument();
    expect(fetchArtifactText).not.toHaveBeenCalled();
  });

  it("loads images from the inline URL without fetching text", () => {
    render(<ArtifactPreview artifact={{ id: "i1", name: "shot.png", mimeType: "image/png" }} />);
    expect(screen.getByRole("img", { name: "shot.png" })).toHaveAttribute("src", "/api/artifacts/i1?inline=true");
    expect(fetchArtifactText).not.toHaveBeenCalled();
  });
});
