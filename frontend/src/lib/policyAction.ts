import { displayPath, hideAbsolutePaths } from "./pathDisplay";

/** The structured record the action policy files when a tool call needs a human. */
export interface PolicyAction {
  reasonCode: string;
  /** Why the policy stopped this action, written by the backend. */
  reasonText: string;
  toolName: string | null;
  permissionKind: string | null;
  command: string | null;
  arguments: Record<string, unknown>;
  raw: unknown;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

export function parsePolicyAction(text: string | null | undefined): PolicyAction | null {
  if (!text) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return null;
  }
  const record = asRecord(raw);
  if (!record || record.kind !== "policy_action" || typeof record.reason_code !== "string" || typeof record.reason_text !== "string") return null;
  const fields = asRecord(record.fields) ?? {};
  const context = typeof fields.context === "string" ? fields.context : "";
  const toolName = /tool:\s*([^;]+)/.exec(context)?.[1]?.trim() || null;
  const permissionKind = /permission kind:\s*([^;]+)/.exec(context)?.[1]?.trim() || null;
  let args: Record<string, unknown> = {};
  if (typeof fields.arguments === "string" && fields.arguments) {
    try {
      args = asRecord(JSON.parse(fields.arguments)) ?? { value: fields.arguments };
    } catch {
      args = { value: fields.arguments };
    }
  }
  const command = typeof fields.command === "string" && fields.command ? fields.command : null;
  return { reasonCode: record.reason_code, reasonText: record.reason_text, toolName, permissionKind, command, arguments: args, raw };
}

/** What kind of thing the agent wants to do, in the same families the job feed groups tool calls into. */
export type ActionKind = "execute" | "read" | "search" | "edit" | "create" | "web" | "other";

const CREATE_TOOLS = new Set(["create", "create_file", "Write", "write"]);
const FILE_SEARCH_TOOLS = new Set(["glob", "Glob", "file_search"]);
const TEXT_SEARCH_TOOLS = new Set(["grep", "Grep", "grep_search", "semantic_search", "search"]);

function isSearch(action: PolicyAction): boolean {
  if (action.toolName && (FILE_SEARCH_TOOLS.has(action.toolName) || TEXT_SEARCH_TOOLS.has(action.toolName))) return true;
  const args = action.arguments;
  return action.permissionKind === "read" && actionPath(args) === null && (typeof args.pattern === "string" || typeof args.query === "string");
}

export function actionKind(action: PolicyAction): ActionKind {
  if (isSearch(action)) return "search";
  switch (action.permissionKind) {
    case "shell": return "execute";
    case "read": return "read";
    case "write": return action.toolName && CREATE_TOOLS.has(action.toolName) ? "create" : "edit";
    case "url": return "web";
  }
  return action.command ? "execute" : "other";
}

/** The command a shell action runs, from the policy record or the tool arguments. */
export function actionCommand(action: PolicyAction): string | null {
  if (action.command) return action.command;
  return typeof action.arguments.command === "string" && action.arguments.command ? action.arguments.command : null;
}

function actionPath(args: Record<string, unknown>): string | null {
  for (const key of ["path", "file_path", "filePath"]) {
    if (typeof args[key] === "string" && args[key]) return args[key] as string;
  }
  return null;
}

function oneLine(text: string, max = 80): string {
  const lines = text.trim().split(/\r?\n/);
  const first = lines[0]!.trim();
  if (first.length > max) return `${first.slice(0, max - 1)}…`;
  return lines.length > 1 ? `${first} …` : first;
}

function urlTarget(raw: unknown): string | null {
  if (typeof raw !== "string" || !raw) return null;
  try {
    const url = new URL(raw);
    return `${url.host}${url.pathname === "/" ? "" : url.pathname}`;
  } catch {
    return oneLine(raw);
  }
}

const KIND_FALLBACK: Record<ActionKind, string> = {
  execute: "Run a command?",
  read: "Read a file?",
  search: "Search the code?",
  edit: "Edit a file?",
  create: "Create a file?",
  web: "Fetch a web page?",
  other: "Allow agent action?",
};

/** Search text the agent supplied, quoted as the job feed shows it. */
function searchTerm(args: Record<string, unknown>): string | null {
  const term = args.pattern ?? args.query;
  return typeof term === "string" && term ? oneLine(term, 60) : null;
}

/** A tool identifier as words: "tool_search_tool" -> "tool search tool". */
export function toolWords(name: string): string {
  return name.replace(/^mcp__|^[\w-]+?-mcp-server-/, "").replace(/[_-]+/g, " ").trim();
}

const FOLDER_TOOLS = new Set(["list_dir", "LS", "ls"]);

/**
 * Whether a read targets a folder. Listing tools always do; for a plain view the
 * path is a folder when it ends in a separator or its last segment reads like a
 * directory name (lowercase, no extension) rather than a file such as Makefile.
 */
export function isFolder(toolName: string | null, path: string): boolean {
  if (toolName && FOLDER_TOOLS.has(toolName)) return true;
  if (/[\\/]$/.test(path)) return true;
  const last = path.split(/[\\/]/).pop() ?? "";
  return /^[a-z0-9][a-z0-9_-]*$/.test(last);
}

export interface ApprovalQuestion {
  /** Null when the decision is not a policy-stopped tool call. */
  kind: ActionKind | null;
  /** "Run", "Read", "Edit", "Create", "Fetch", "Use"; empty when the question is free text. */
  verb: string;
  /** What the action touches: a worktree-relative path, a command, a host and path, a tool name. */
  target: string | null;
  /** The whole question as one line, e.g. "Read src/format.ts?". */
  text: string;
}

function question(kind: ActionKind | null, verb: string, target: string | null, fallback: string): ApprovalQuestion {
  return { kind, verb: target ? verb : "", target, text: target ? `${verb} ${target}?` : fallback };
}

/**
 * The decision as a question naming exactly what it touches: "Read src/format.ts?",
 * "Run npm install --save-dev vitest?". Paths are worktree-relative, never absolute.
 */
export function approvalQuestion(description: string, proposedAction: string | null | undefined, worktreeRoot?: string | null): ApprovalQuestion {
  const action = parsePolicyAction(proposedAction);
  if (!action) return question(null, "", null, hideAbsolutePaths(description, worktreeRoot));
  const kind = actionKind(action);
  const path = actionPath(action.arguments);
  const command = actionCommand(action);
  switch (kind) {
    case "execute":
      return question(kind, "Run", command ? oneLine(hideAbsolutePaths(command, worktreeRoot)) : null, KIND_FALLBACK.execute);
    case "read": {
      if (!path) return question(kind, "Read", null, KIND_FALLBACK.read);
      const shown = displayPath(path, worktreeRoot);
      return isFolder(action.toolName, path)
        ? question(kind, "Look inside", `the ${shown} folder`, KIND_FALLBACK.read)
        : question(kind, "Read", shown, KIND_FALLBACK.read);
    }
    case "search": {
      const term = searchTerm(action.arguments);
      const files = (action.toolName && FILE_SEARCH_TOOLS.has(action.toolName)) || (!action.toolName && typeof action.arguments.query !== "string");
      return files
        ? question(kind, "Find files matching", term ? hideAbsolutePaths(term, worktreeRoot) : null, KIND_FALLBACK.search)
        : question(kind, "Search the code for", term ? `"${hideAbsolutePaths(term, worktreeRoot)}"` : null, KIND_FALLBACK.search);
    }
    case "edit":
      return question(kind, "Edit", path ? displayPath(path, worktreeRoot) : null, KIND_FALLBACK.edit);
    case "create":
      return question(kind, "Create", path ? displayPath(path, worktreeRoot) : null, KIND_FALLBACK.create);
    case "web":
      return question(kind, "Fetch", urlTarget(action.arguments.url), KIND_FALLBACK.web);
    default: {
      if (!action.toolName) return question(kind, "", null, KIND_FALLBACK.other);
      const term = searchTerm(action.arguments);
      if (/tool_?search/i.test(action.toolName) && term) {
        return question(kind, "Look up the agent tool", `"${term}"`, KIND_FALLBACK.other);
      }
      const name = toolWords(action.toolName);
      return { kind, verb: "Use", target: name, text: `Use the ${name} tool?` };
    }
  }
}

export function approvalTitle(description: string, proposedAction: string | null | undefined, worktreeRoot?: string | null): string {
  return approvalQuestion(description, proposedAction, worktreeRoot).text;
}
