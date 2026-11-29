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
 * Component-local review comment state for one job. Mutations refetch the list
 * and rethrow so callers can show the server's error next to the control used.
 */
export function useReviewComments(jobId: string): ReviewCommentsApi {
  const [comments, setComments] = useState<ReviewComment[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const currentJob = useRef(jobId);

  const refetch = useCallback(async () => {
    const requested = jobId;
    try {
      const list = await fetchReviewComments(requested);
      if (currentJob.current !== requested) return;
      setComments(Array.isArray(list) ? list : []);
      setError(null);
    } catch (err) {
      if (currentJob.current !== requested) return;
      setError(errorMessage(err));
    }
  }, [jobId]);

  useEffect(() => {
    let cancelled = false;
    currentJob.current = jobId;
    setComments([]);
    setError(null);
    setLoading(true);
    fetchReviewComments(jobId)
      .then((list) => {
        if (!cancelled) setComments(Array.isArray(list) ? list : []);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [jobId]);

  const create = useCallback(
    async (comment: NewReviewComment) => {
      await createReviewComment(jobId, comment);
      await refetch();
    },
    [jobId, refetch],
  );

  const update = useCallback(
    async (commentId: string, patch: UpdateReviewCommentRequest) => {
      await updateReviewComment(jobId, commentId, patch);
      await refetch();
    },
    [jobId, refetch],
  );

  const remove = useCallback(
    async (commentId: string) => {
      await deleteReviewComment(jobId, commentId);
      await refetch();
    },
    [jobId, refetch],
  );

  return { comments, loading, error, refetch, create, update, remove };
}
