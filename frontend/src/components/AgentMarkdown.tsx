import { memo, Component, Children, isValidElement, cloneElement, useContext, useMemo, type ReactNode, type ReactElement } from "react";
import { WorktreeRootContext } from "../lib/worktreeRootContext";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import SyntaxHighlighter from "react-syntax-highlighter/dist/esm/prism-async-light";
import { oneDark } from "react-syntax-highlighter/dist/esm/styles/prism";
import { hideAbsolutePaths, splitAbsolutePaths } from "../lib/pathDisplay";

/** Minimal HAST shapes walked by {@link rehypeHideAbsolutePaths}. */
interface HastText { type: "text"; value: string }
interface HastElement {
  type: "element";
  tagName: string;
  properties?: Record<string, unknown>;
  children: HastNode[];
}
type HastNode = HastText | HastElement | { type: string; children?: HastNode[] };

const PATH_CHIP_CLASS = "inline-flex items-center gap-0.5 px-1 py-0 rounded bg-muted/40 border border-border/30 text-[0.75rem] font-mono text-primary/80 hover:text-primary hover:bg-primary/10 transition-colors cursor-default";

/**
 * Shorten absolute paths in rendered prose after parsing, keeping the full path
 * in a tooltip. Fenced code and link destinations stay verbatim; inline code is
 * shortened only when it is nothing but a path.
 */
function rehypeHideAbsolutePaths(worktreeRoot: string | null | undefined) {
  const visit = (node: HastNode) => {
    if (!("children" in node) || !node.children) return;
    if (node.type === "element") {
      const el = node as HastElement;
      if (el.tagName === "pre") return;
      if (el.tagName === "code") {
        const first = el.children.length === 1 ? el.children[0] : undefined;
        const only = first?.type === "text" ? (first as HastText) : null;
        if (!only) return;
        const segments = splitAbsolutePaths(only.value.trim(), worktreeRoot);
        const lone = segments.length === 1 ? segments[0] : undefined;
        if (lone?.raw) {
          only.value = lone.text;
          el.properties = { ...el.properties, title: lone.raw, dataRawPath: "" };
        }
        return;
      }
    }
    node.children = node.children.flatMap((child): HastNode[] => {
      if (child.type !== "text") {
        visit(child);
        return [child];
      }
      const segments = splitAbsolutePaths((child as HastText).value, worktreeRoot);
      if (!segments.some((s) => s.raw)) return [child];
      return segments.map((s): HastNode => s.raw
        ? { type: "element", tagName: "span", properties: { title: s.raw, className: PATH_CHIP_CLASS, dataRawPath: "" }, children: [{ type: "text", value: s.text }] }
        : { type: "text", value: s.text });
    });
  };
  return () => (tree: HastNode) => visit(tree);
}

/** Job worktree used to show agent-written paths relative to the repository. */

/** Error boundary for markdown rendering — shows raw text on crash. */
class MarkdownErrorBoundary extends Component<{ fallback: string; children: ReactNode }, { hasError: boolean }> {
  state = { hasError: false };
  static getDerivedStateFromError() { return { hasError: true }; }
  render() {
    if (this.state.hasError) return <pre className="text-xs whitespace-pre-wrap">{this.props.fallback}</pre>;
    return this.props.children;
  }
}

/** Highlight substring matches inside a text string. */
function highlightText(text: string, query: string): ReactNode {
  if (!query) return text;
  const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`(${escaped})`, "gi");
  const parts = text.split(re);
  if (parts.length === 1) return text;
  return parts.map((part, i) =>
    re.test(part)
      ? <mark key={i} className="bg-yellow-400/50 text-foreground rounded-sm px-0.5 ring-1 ring-yellow-400/40">{part}</mark>
      : <span key={i}>{part}</span>,
  );
}

/**
 * Detect file-path-like strings in text and wrap them as styled chips.
 * Matches patterns like `src/foo/bar.ts`, `backend/models/api.py`, `./config.json`.
 * Avoids false positives by requiring a directory separator and a file extension.
 */
const FILE_PATH_RE = /(?:^|(?<=[\s`"'(]))(\.{0,2}\/)?([a-zA-Z0-9_\-.]+\/)+[a-zA-Z0-9_\-.]+\.[a-zA-Z]{1,10}(?=[\s`"'),.:;]|$)/g;

function linkifyFilePaths(text: string): ReactNode {
  const parts: ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  // Reset lastIndex for global regex
  FILE_PATH_RE.lastIndex = 0;
  while ((match = FILE_PATH_RE.exec(text)) !== null) {
    const before = text.slice(lastIndex, match.index);
    if (before) parts.push(before);
    const filePath = match[0];
    parts.push(
      <span
        key={match.index}
        className="inline-flex items-center gap-0.5 px-1 py-0 rounded bg-muted/40 border border-border/30 text-[0.75rem] font-mono text-primary/80 hover:text-primary hover:bg-primary/10 transition-colors cursor-default"
        title={filePath}
      >
        {filePath}
      </span>,
    );
    lastIndex = match.index + filePath.length;
  }
  if (lastIndex === 0) return text; // no matches
  const tail = text.slice(lastIndex);
  if (tail) parts.push(tail);
  return <>{parts}</>;
}

/** Recursively walk React children, applying highlighter to string nodes. */
function mapChildren(children: ReactNode, mapper: (text: string) => ReactNode, skipPathChips = false): ReactNode {
  return Children.map(children, (child) => {
    if (typeof child === "string") return mapper(child);
    if (isValidElement(child) && child.props.children) {
      if (skipPathChips && (child.props as Record<string, unknown>)["data-raw-path"] !== undefined) return child;
      return cloneElement(child as ReactElement<{ children?: ReactNode }>, {}, mapChildren(child.props.children, mapper, skipPathChips));
    }
    return child;
  });
}

const HEADING_CLASSES = [
  "text-[1.0625rem] sm:text-base font-semibold mb-1 mt-2 first:mt-0",
  "text-[0.9375rem] sm:text-sm font-semibold mb-1 mt-2 first:mt-0",
  "text-[0.9375rem] sm:text-sm font-medium mb-1 mt-1 first:mt-0",
];

/**
 * Shared markdown renderer for agent messages. `headingOffset` demotes Markdown
 * headings (capped at h6) when the message sits under a page heading, keeping
 * the visual size of the original level.
 */
export const AgentMarkdown = memo(function AgentMarkdown({ content, highlight, headingOffset = 0 }: {
  content: string;
  highlight?: string;
  headingOffset?: number;
}) {
  const worktreeRoot = useContext(WorktreeRootContext);
  const fallback = useMemo(() => hideAbsolutePaths(content, worktreeRoot), [content, worktreeRoot]);
  const rehypePlugins = useMemo(() => [rehypeHideAbsolutePaths(worktreeRoot)], [worktreeRoot]);
  // Build a text processing pipeline: file path linkification → search highlight
  const processText = (children: ReactNode) => {
    let result = mapChildren(children, linkifyFilePaths, true);
    if (highlight) {
      result = mapChildren(result, (t) => highlightText(t, highlight));
    }
    return result;
  };
  const heading = (level: number) => ({ children }: { children?: ReactNode }) => {
    const Tag = `h${Math.min(level + headingOffset, 6)}` as "h1";
    return <Tag className={HEADING_CLASSES[level - 1]}>{level <= 3 ? processText(children) : children}</Tag>;
  };
  return (
    <MarkdownErrorBoundary fallback={fallback}>
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      rehypePlugins={rehypePlugins}
      components={{
        p: ({ children }) => <p className="mb-2 last:mb-0">{processText(children)}</p>,
        ul: ({ children }) => <ul className="mb-2 pl-4 list-disc space-y-0.5">{children}</ul>,
        ol: ({ children }) => <ol className="mb-2 pl-4 list-decimal space-y-0.5">{children}</ol>,
        li: ({ children }) => <li className="leading-relaxed">{processText(children)}</li>,
        h1: heading(1),
        h2: heading(2),
        h3: heading(3),
        ...(headingOffset > 0 ? { h4: heading(4), h5: heading(5), h6: heading(6) } : {}),
        blockquote: ({ children }) => (
          <blockquote className="border-l-2 border-muted-foreground/40 pl-3 text-muted-foreground italic my-2">
            {children}
          </blockquote>
        ),
        code: ({ className, children, title }) => {
          const match = /language-(\w+)/.exec(className ?? "");
          const lang = match ? match[1] : undefined;
          const code = String(children).replace(/\n$/, "");
          return lang ? (
            <div className="my-2 rounded-md border border-border overflow-hidden">
              <SyntaxHighlighter
                language={lang}
                style={oneDark}
                customStyle={{
                  margin: 0,
                  padding: "0.5rem 0.75rem",
                  background: "var(--background)",
                  fontSize: "0.75rem",
                  lineHeight: "1.55",
                }}
                wrapLongLines={false}
              >
                {code}
              </SyntaxHighlighter>
            </div>
          ) : className?.startsWith("language-") ? (
            <pre className="bg-background border border-border rounded-md p-2 sm:p-3 my-2 overflow-x-auto max-w-full text-[0.8125rem] sm:text-xs font-mono">
              <code>{children}</code>
            </pre>
          ) : (
            <code title={title} className="bg-background border border-border rounded px-1 py-0.5 text-[0.8125rem] sm:text-xs font-mono">
              {children}
            </code>
          );
        },
        a: ({ href, children }) => (
          <a href={href} target="_blank" rel="noreferrer" className="text-primary underline underline-offset-2 hover:opacity-80">
            {children}
          </a>
        ),
        hr: () => <hr className="border-border my-2" />,
        table: ({ children }) => (
          <div className="overflow-x-auto my-2">
            <table className="text-xs border-collapse w-full">{children}</table>
          </div>
        ),
        th: ({ children }) => (
          <th className="border border-border px-2 py-1 bg-muted font-semibold text-left">{children}</th>
        ),
        td: ({ children }) => (
          <td className="border border-border px-2 py-1">{children}</td>
        ),
      }}
    >
      {content}
    </ReactMarkdown>
    </MarkdownErrorBoundary>
  );
});
