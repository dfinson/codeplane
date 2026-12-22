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

const KIND_HEADLINES: Record<string, string> = {
  shell: "shell command",
  write: "file write",
  read: "file read",
  url: "web request",
};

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

/** A question the user can answer at a glance, in place of the stored audit description. */
export function approvalTitle(description: string, proposedAction: string | null | undefined): string {
  const action = parsePolicyAction(proposedAction);
  if (!action) return description;
  const kind = action.permissionKind ? KIND_HEADLINES[action.permissionKind] : undefined;
  if (kind) return `Allow ${kind}?`;
  if (action.permissionKind === "mcp" && action.toolName) return `Allow MCP tool ${action.toolName}?`;
  return action.toolName ? `Allow ${action.toolName}?` : "Allow agent action?";
}

/** One line for compact surfaces such as board cards: the question plus the exact command, when there is one. */
export function approvalSummary(description: string, proposedAction: string | null | undefined): string {
  const title = approvalTitle(description, proposedAction);
  const command = parsePolicyAction(proposedAction)?.command;
  return command ? `${title} ${command}` : title;
}
