import { useRef, useState } from "react";
import { CheckCircle2, ChevronDown, ChevronRight } from "lucide-react";
import { cn } from "../lib/utils";
import type { ReviewComment, UpdateReviewCommentRequest } from "../api/types";
import { ReviewCommentComposer } from "./ReviewCommentComposer";
import { errorMessage } from "./useReviewComments";

function formatCommentTime(iso: string, now: number = Date.now()): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return iso;
  const seconds = Math.round((now - then) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ago`;
  return new Date(iso).toLocaleDateString();
}

const actionClass =
  "rounded px-1.5 py-0.5 text-[0.75rem] text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary disabled:opacity-50";

interface CommentItemProps {
  comment: ReviewComment;
  isRoot: boolean;
  onUpdate: (commentId: string, update: UpdateReviewCommentRequest) => Promise<void>;
  onDelete: (commentId: string) => Promise<void>;
}

function CommentItem({ comment, isRoot, onUpdate, onDelete }: CommentItemProps) {
  const [editing, setEditing] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const editButtonRef = useRef<HTMLButtonElement>(null);
  const deleteButtonRef = useRef<HTMLButtonElement>(null);

  const runAction = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const kind = isRoot ? "comment" : "reply";

  return (
    <div className="flex flex-col gap-1" data-testid={`review-comment-${comment.id}`}>
      <div className="flex items-center gap-2 text-[0.75rem]">
        <span className="font-semibold text-foreground">{comment.author}</span>
        <time dateTime={comment.createdAt} title={new Date(comment.createdAt).toLocaleString()} className="text-muted-foreground">
          {formatCommentTime(comment.createdAt)}
        </time>
        {comment.updatedAt !== comment.createdAt && <span className="text-muted-foreground/70">(edited)</span>}
      </div>
      {editing ? (
        <ReviewCommentComposer
          label={`Edit ${kind}`}
          submitLabel="Save"
          initialBody={comment.body}
          onSubmit={async (body) => {
            await onUpdate(comment.id, { body });
            setEditing(false);
            requestAnimationFrame(() => editButtonRef.current?.focus());
          }}
          onCancel={() => {
            setEditing(false);
            requestAnimationFrame(() => editButtonRef.current?.focus());
          }}
        />
      ) : (
        <p className="whitespace-pre-wrap break-words text-xs text-foreground">{comment.body}</p>
      )}
      {!editing && (
        <div className="flex flex-wrap items-center gap-1">
          <button ref={editButtonRef} type="button" className={actionClass} onClick={() => setEditing(true)} aria-label={`Edit ${kind}`}>
            Edit
          </button>
          {confirmingDelete ? (
            <span className="flex items-center gap-1" role="group" aria-label={`Confirm deleting this ${kind}`}>
              <span className="text-[0.75rem] text-red-400">
                {isRoot ? "Delete this comment and its replies?" : "Delete this reply?"}
              </span>
              <button
                type="button"
                className={cn(actionClass, "text-red-400")}
                disabled={busy}
                autoFocus
                onClick={() => void runAction(() => onDelete(comment.id))}
              >
                Confirm delete
              </button>
              <button
                type="button"
                className={actionClass}
                disabled={busy}
                onClick={() => {
                  setConfirmingDelete(false);
                  requestAnimationFrame(() => deleteButtonRef.current?.focus());
                }}
              >
                Keep
              </button>
            </span>
          ) : (
            <button
              ref={deleteButtonRef}
              type="button"
              className={actionClass}
              onClick={() => setConfirmingDelete(true)}
              aria-label={`Delete ${kind}`}
            >
              Delete
            </button>
          )}
        </div>
      )}
      {error && (
        <p role="alert" className="text-[0.75rem] text-red-400">
          {error}
        </p>
      )}
    </div>
  );
}

export interface ReviewCommentThreadProps {
  root: ReviewComment;
  replies: ReviewComment[];
  outdated?: boolean;
  onReply: (parentCommentId: string, body: string) => Promise<void>;
  onUpdate: (commentId: string, update: UpdateReviewCommentRequest) => Promise<void>;
  onDelete: (commentId: string) => Promise<void>;
}

export function ReviewCommentThread({ root, replies, outdated, onReply, onUpdate, onDelete }: ReviewCommentThreadProps) {
  const [expanded, setExpanded] = useState(!root.resolved);
  const [replying, setReplying] = useState(false);
  const [resolving, setResolving] = useState(false);
  const [resolveError, setResolveError] = useState<string | null>(null);
  const replyButtonRef = useRef<HTMLButtonElement>(null);

  const location = root.line != null
    ? `${root.side === "old" ? "old" : "new"} line ${root.line}${root.endLine && root.endLine !== root.line ? `-${root.endLine}` : ""}`
    : "file";

  const toggleResolved = async () => {
    const next = !root.resolved;
    setResolving(true);
    setResolveError(null);
    try {
      await onUpdate(root.id, { resolved: next });
      setExpanded(!next);
    } catch (err) {
      setResolveError(errorMessage(err));
    } finally {
      setResolving(false);
    }
  };

  const firstLine = root.body.split("\n")[0];

  return (
    <section
      aria-label={`Review thread on ${location}`}
      className={cn(
        "my-1 rounded-md border bg-card px-2.5 py-2 font-sans",
        root.resolved ? "border-border/60" : "border-primary/40",
      )}
    >
      {root.resolved && (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
          className="flex w-full items-center gap-1.5 text-left text-[0.75rem] text-muted-foreground hover:text-foreground"
        >
          {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          <CheckCircle2 size={12} className="text-green-400" />
          <span className="font-medium">Resolved</span>
          <span className="min-w-0 flex-1 truncate">
            {root.author}: {firstLine}
          </span>
          {replies.length > 0 && (
            <span>
              {replies.length} {replies.length === 1 ? "reply" : "replies"}
            </span>
          )}
        </button>
      )}
      {(expanded || !root.resolved) && (
        <div className={cn("flex flex-col gap-2", root.resolved && "mt-2")}>
          {outdated && (
            <div className="flex items-center gap-2 text-[0.75rem] text-muted-foreground">
              <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1 font-semibold text-amber-400">Outdated</span>
              <span>Was on {location}</span>
            </div>
          )}
          <CommentItem comment={root} isRoot onUpdate={onUpdate} onDelete={onDelete} />
          {replies.length > 0 && (
            <div className="ml-3 flex flex-col gap-2 border-l border-border pl-2.5">
              {replies.map((reply) => (
                <CommentItem key={reply.id} comment={reply} isRoot={false} onUpdate={onUpdate} onDelete={onDelete} />
              ))}
            </div>
          )}
          {replying ? (
            <ReviewCommentComposer
              label="Reply to thread"
              submitLabel="Reply"
              onSubmit={async (body) => {
                await onReply(root.id, body);
                setReplying(false);
                requestAnimationFrame(() => replyButtonRef.current?.focus());
              }}
              onCancel={() => {
                setReplying(false);
                requestAnimationFrame(() => replyButtonRef.current?.focus());
              }}
            />
          ) : (
            <div className="flex items-center gap-1 border-t border-border/50 pt-1.5">
              <button ref={replyButtonRef} type="button" className={actionClass} onClick={() => setReplying(true)}>
                Reply
              </button>
              <button type="button" className={actionClass} disabled={resolving} onClick={() => void toggleResolved()}>
                {root.resolved ? "Unresolve" : "Resolve"}
              </button>
            </div>
          )}
          {resolveError && (
            <p role="alert" className="text-[0.75rem] text-red-400">
              {resolveError}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
