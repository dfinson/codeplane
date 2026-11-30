import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/client", () => ({
  fetchReviewComments: vi.fn(),
  createReviewComment: vi.fn(),
  updateReviewComment: vi.fn(),
  deleteReviewComment: vi.fn(),
}));

import {
  createReviewComment,
  deleteReviewComment,
  fetchReviewComments,
} from "../../api/client";
import type { ReviewComment } from "../../api/types";
import { useReviewComments } from "../useReviewComments";

function comment(id: string, overrides: Partial<ReviewComment> = {}): ReviewComment {
  return {
    id,
    jobId: "job-1",
    filePath: "src/a.ts",
    hunkKey: "abc",
    side: "new",
    line: 1,
    endLine: null,
    body: id,
    author: "operator",
    parentCommentId: null,
    resolved: false,
    resolvedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    outdated: false,
    ...overrides,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

beforeEach(() => {
  vi.mocked(fetchReviewComments).mockReset();
  vi.mocked(createReviewComment).mockReset();
  vi.mocked(deleteReviewComment).mockReset();
});

describe("useReviewComments", () => {
  it("ignores a slow earlier read that resolves after a newer one", async () => {
    const slow = deferred<ReviewComment[]>();
    vi.mocked(fetchReviewComments)
      .mockImplementationOnce(() => slow.promise)
      .mockResolvedValueOnce([comment("new")]);

    const { result } = renderHook(() => useReviewComments("job-1"));
    await act(async () => {
      await result.current.refetch();
    });
    expect(result.current.comments.map((c) => c.id)).toEqual(["new"]);

    await act(async () => {
      slow.resolve([comment("stale")]);
      await slow.promise;
    });
    expect(result.current.comments.map((c) => c.id)).toEqual(["new"]);
  });

  it("shows a created comment even when the follow-up refetch fails", async () => {
    vi.mocked(fetchReviewComments)
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error("network down"));
    vi.mocked(createReviewComment).mockResolvedValue(comment("c1"));

    const { result } = renderHook(() => useReviewComments("job-1"));
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.create({ filePath: "src/a.ts", hunkKey: "abc", side: "new", line: 1, body: "c1" });
    });
    expect(result.current.comments.map((c) => c.id)).toEqual(["c1"]);
    expect(result.current.error).toBe("network down");
  });

  it("removes a deleted root together with its replies", async () => {
    vi.mocked(fetchReviewComments)
      .mockResolvedValueOnce([comment("root"), comment("reply", { parentCommentId: "root" }), comment("other")])
      .mockImplementationOnce(() => new Promise(() => {}));
    vi.mocked(deleteReviewComment).mockResolvedValue(undefined);

    const { result } = renderHook(() => useReviewComments("job-1"));
    await waitFor(() => expect(result.current.comments).toHaveLength(3));
    act(() => {
      void result.current.remove("root");
    });
    await waitFor(() => expect(result.current.comments.map((c) => c.id)).toEqual(["other"]));
  });
});
