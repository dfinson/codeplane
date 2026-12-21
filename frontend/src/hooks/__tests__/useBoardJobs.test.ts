import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import { useStore } from "../../store";
import { makeJob } from "../../test/factories";

vi.mock("../../api/client", () => ({ fetchJobs: vi.fn() }));

import { fetchJobs } from "../../api/client";
import { useBoardJobs } from "../useBoardJobs";

beforeEach(() => {
  vi.mocked(fetchJobs).mockReset();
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
});
