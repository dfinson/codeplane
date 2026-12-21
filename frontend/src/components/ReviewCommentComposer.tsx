import { useEffect, useId, useRef, useState } from "react";
import { Button } from "./ui/button";
import { errorMessage } from "./useReviewComments";

interface ReviewCommentComposerProps {
  label: string;
  submitLabel?: string;
  initialBody?: string;
  onSubmit: (body: string) => Promise<void>;
  onCancel: () => void;
}

export function ReviewCommentComposer({
  label,
  submitLabel = "Comment",
  initialBody = "",
  onSubmit,
  onCancel,
}: ReviewCommentComposerProps) {
  const [body, setBody] = useState(initialBody);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const id = useId();

  useEffect(() => {
    textareaRef.current?.focus();
  }, []);

  const submit = async () => {
    const trimmed = body.trim();
    if (!trimmed || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await onSubmit(trimmed);
    } catch (err) {
      setError(errorMessage(err));
      setSubmitting(false);
    }
  };

  return (
    <div className="flex flex-col gap-1.5 rounded-md border border-border bg-background p-2">
      <label htmlFor={id} className="sr-only">
        {label}
      </label>
      <textarea
        id={id}
        ref={textareaRef}
        value={body}
        onChange={(e) => setBody(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            onCancel();
          } else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            void submit();
          }
        }}
        rows={3}
        placeholder="Leave a comment"
        className="w-full resize-y rounded border border-border bg-card px-2 py-1 text-xs text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
      />
      {error && (
        <p role="alert" className="text-[0.75rem] text-red-400">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-1.5">
        <Button type="button" size="sm" variant="ghost" onClick={onCancel} disabled={submitting}>
          Cancel
        </Button>
        <Button type="button" size="sm" onClick={() => void submit()} disabled={submitting || !body.trim()}>
          {submitLabel}
        </Button>
      </div>
    </div>
  );
}
