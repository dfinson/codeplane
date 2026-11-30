import { useCallback, useEffect, useRef, useState } from "react";
import {
  createReviewComment,
  deleteReviewComment,
  fetchReviewComments,
  updateReviewComment,
  type NewReviewComment,
} from "../api/client";
import type { ReviewComment, UpdateReviewCommentRequest } from "../api/types";

export interface ReviewCommentsApi {
  comments: ReviewComment[];
  loading: boolean;
  error: string | null;
  refetch: () => Promise<void>;
  create: (comment: NewReviewComment) => Promise<void>;
  update: (commentId: string, update: UpdateReviewCommentRequest) => Promise<void>;
  remove: (commentId: string) => Promise<void>;
}

export function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "Request failed";
}

/**
 * Component-local review comment state for one job. Every list read takes a
 * sequence number and only the newest read is applied, so a slow response can't
 * overwrite a newer one. Mutations merge the server's response immediately,
 * then refetch so `outdated` is recomputed, and rethrow so callers can show the
 * server's error next to the control used.
 */
export function useReviewComments(jobId: string): ReviewCommentsApi {
  const [comments, setComments] = useState<ReviewComment[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const currentJob = useRef(jobId);
  const readSeq = useRef(0);

  const load = useCallback(async (requested: string) => {
    const seq = ++readSeq.current;
    try {
      const list = await fetchReviewComments(requested);
      if (currentJob.current !== requested || seq !== readSeq.current) return;
      setComments(Array.isArray(list) ? list : []);
      setError(null);
    } catch (err) {
      if (currentJob.current !== requested || seq !== readSeq.current) return;
      setError(errorMessage(err));
    }
  }, []);

  const refetch = useCallback(() => load(jobId), [jobId, load]);

  useEffect(() => {
    let cancelled = false;
    currentJob.current = jobId;
    setComments([]);
    setError(null);
    setLoading(true);
    void load(jobId).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [jobId, load]);

  const create = useCallback(
    async (comment: NewReviewComment) => {
      const created = await createReviewComment(jobId, comment);
      if (currentJob.current !== jobId) return;
      if (created && typeof created === "object" && "id" in created) {
        // Invalidate any read already in flight: it predates this comment.
        readSeq.current += 1;
        setComments((prev) => [...prev.filter((c) => c.id !== created.id), created]);
      }
      await refetch();
    },
    [jobId, refetch],
  );

  const update = useCallback(
    async (commentId: string, patch: UpdateReviewCommentRequest) => {
      const updated = await updateReviewComment(jobId, commentId, patch);
      if (currentJob.current !== jobId) return;
      if (updated && typeof updated === "object" && "id" in updated) {
        readSeq.current += 1;
        setComments((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
      }
      await refetch();
    },
    [jobId, refetch],
  );

  const remove = useCallback(
    async (commentId: string) => {
      await deleteReviewComment(jobId, commentId);
      if (currentJob.current !== jobId) return;
      readSeq.current += 1;
      setComments((prev) => prev.filter((c) => c.id !== commentId && c.parentCommentId !== commentId));
      await refetch();
    },
    [jobId, refetch],
  );

  return { comments, loading, error, refetch, create, update, remove };
}
