import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";

vi.mock("../../api/client", () => ({ fetchJobs: vi.fn(), fetchJob: vi.fn() }));

import { fetchJob, fetchJobs } from "../../api/client";
import { useBoardJobs } from "../useBoardJobs";

beforeEach(() => {
  vi.mocked(fetchJobs).mockReset();
  vi.mocked(fetchJob).mockReset();
  useStore.setState({ jobs: {}, connectionStatus: "connected" });
});

describe("useBoardJobs", () => {
  it("follows the cursor until every page is in the store", async () => {
    vi.mocked(fetchJobs)
      .mockResolvedValueOnce({ items: [makeJob({ id: "j1" })], cursor: "c2", hasMore: true } as never)
      .mockResolvedValueOnce({ items: [makeJob({ id: "j2" })], cursor: null, hasMore: false } as never);

    const { result } = renderHook(() => useBoardJobs());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(fetchJobs).toHaveBeenCalledTimes(2);
    expect(vi.mocked(fetchJobs).mock.calls[1]![0]).toMatchObject({ cursor: "c2", archived: false });
    expect(Object.keys(useStore.getState().jobs).sort()).toEqual(["j1", "j2"]);
    expect(result.current.error).toBeNull();
  });

  it("reports a failure and loads again on retry", async () => {
    vi.mocked(fetchJobs)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ items: [makeJob({ id: "j1" })], cursor: null, hasMore: false } as never);

    const { result } = renderHook(() => useBoardJobs());
    await waitFor(() => expect(result.current.error).toBe("offline"));

    act(() => result.current.retry());
    await waitFor(() => expect(result.current.error).toBeNull());
    await waitFor(() => expect(useStore.getState().jobs.j1).toBeDefined());
  });

  it("reloads when the event stream reconnects", async () => {
    vi.mocked(fetchJobs).mockResolvedValue({ items: [], cursor: null, hasMore: false } as never);
    renderHook(() => useBoardJobs());
    await waitFor(() => expect(fetchJobs).toHaveBeenCalledTimes(1));

    act(() => useStore.setState({ connectionStatus: "reconnecting" }));
    act(() => useStore.setState({ connectionStatus: "connected" }));
    await waitFor(() => expect(fetchJobs).toHaveBeenCalledTimes(2));
  });

  it("refreshes cached board jobs that a completed reload no longer lists", async () => {
    useStore.setState({
      jobs: {
        kept: makeJob({ id: "kept", state: "running" }),
        gone: makeJob({ id: "gone", state: "running" }),
        canceled: makeJob({ id: "canceled", state: "canceled" }),
      },
    });
    vi.mocked(fetchJobs).mockResolvedValue({ items: [makeJob({ id: "kept", state: "running" })], cursor: null, hasMore: false } as never);
    vi.mocked(fetchJob).mockResolvedValue(makeJob({ id: "gone", state: "completed", archivedAt: "2025-01-01T00:00:00Z" }) as never);

    const { result } = renderHook(() => useBoardJobs());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(fetchJob).toHaveBeenCalledTimes(1);
    expect(fetchJob).toHaveBeenCalledWith("gone");
    expect(useStore.getState().jobs.gone!.archivedAt).toBe("2025-01-01T00:00:00Z");
  });

  it("does not reconcile against a listing that stopped before its last page", async () => {
    useStore.setState({ jobs: { gone: makeJob({ id: "gone", state: "running" }) } });
    vi.mocked(fetchJobs)
      .mockResolvedValueOnce({ items: [], cursor: "c2", hasMore: true } as never)
      .mockRejectedValueOnce(new Error("offline"));

    const { result } = renderHook(() => useBoardJobs());
    await waitFor(() => expect(result.current.error).toBe("offline"));

    expect(fetchJob).not.toHaveBeenCalled();
  });
});
