import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { ProposedAction } from "../ProposedAction";
import { approvalTitle, parsePolicyAction } from "../../lib/policyAction";

function policy(fields: Record<string, unknown>, reason = "incomplete_evidence"): string {
  return JSON.stringify({ kind: "policy_action", reason_code: reason, reason_text: `Stopped: ${reason}.`, decision_id: "d1", fields });
}

const shell = policy({
  command: "git push origin main",
  context: "Native tool: powershell; permission kind: shell",
  arguments: JSON.stringify({ command: "git push origin main", description: "Push the branch", mode: "sync" }),
});

describe("parsePolicyAction", () => {
  it("reads tool, permission kind, command and arguments from the policy record", () => {
    expect(parsePolicyAction(shell)).toMatchObject({
      reasonCode: "incomplete_evidence",
      reasonText: "Stopped: incomplete_evidence.",
      toolName: "powershell",
      permissionKind: "shell",
      command: "git push origin main",
      arguments: { description: "Push the branch", mode: "sync" },
    });
  });

  it("rejects text that is not a policy action", () => {
    expect(parsePolicyAction("rm -rf build")).toBeNull();
    expect(parsePolicyAction(JSON.stringify({ kind: "other" }))).toBeNull();
    expect(parsePolicyAction(JSON.stringify({ kind: "policy_action", reason_code: "hard_gate", fields: {} }))).toBeNull();
  });
});

describe("approvalTitle", () => {
  it("asks a plain question about the action", () => {
    expect(approvalTitle("The safety check could not gather enough evidence to clear this action on its own.", shell)).toBe("Allow shell command?");
    expect(approvalTitle("x", policy({ context: "Native tool: github; permission kind: mcp" }))).toBe("Allow MCP tool github?");
    expect(approvalTitle("x", policy({ context: "Native tool: report_intent; permission kind: custom-tool" }))).toBe("Allow report_intent?");
  });

  it("keeps the description for anything else", () => {
    expect(approvalTitle("Delete the build folder", "rm -rf build")).toBe("Delete the build folder");
  });
});

describe("ProposedAction", () => {
  it("shows the reason, command and remaining arguments, with the raw record collapsed", () => {
    render(<ProposedAction text={shell} />);
    expect(screen.getByText("Stopped: incomplete_evidence.")).toBeInTheDocument();
    expect(screen.getByText("Push the branch")).toBeInTheDocument();
    expect(screen.getByText("git push origin main")).toBeInTheDocument();
    expect(screen.getByText("mode")).toBeInTheDocument();
    expect(screen.queryByText("command")).not.toBeInTheDocument();
    expect(screen.getByText("Technical details").closest("details")).not.toHaveAttribute("open");
  });

  it("falls back to the verbatim text", () => {
    render(<ProposedAction text="rm -rf build" />);
    expect(screen.getByText("rm -rf build")).toBeInTheDocument();
  });
});
