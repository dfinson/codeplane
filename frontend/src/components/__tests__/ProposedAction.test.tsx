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
  it("renders a shell approval like the transcript tool call, with the raw record collapsed", () => {
    render(<ProposedAction text={shell} />);
    expect(screen.getByText("Stopped: incomplete_evidence.")).toBeInTheDocument();
    expect(screen.getByText("Push the branch")).toBeInTheDocument();
    expect(screen.getByText("git push origin main")).toBeInTheDocument();
    expect(screen.getByText("$")).toBeInTheDocument();
    expect(screen.queryByText("mode")).not.toBeInTheDocument();
    expect(screen.getByText("Technical details").closest("details")).not.toHaveAttribute("open");
  });

  it("puts each chained statement on its own line", () => {
    const chained = policy({
      command: `cd app; npm ci && npm test -- --grep "a; b" || echo failed`,
      context: "Native tool: bash; permission kind: shell",
      arguments: JSON.stringify({ command: "x" }),
    });
    render(<ProposedAction text={chained} />);
    expect(screen.getByText("cd app")).toBeInTheDocument();
    expect(screen.getByText("npm ci")).toBeInTheDocument();
    expect(screen.getByText(`npm test -- --grep "a; b"`)).toBeInTheDocument();
    expect(screen.getByText("echo failed")).toBeInTheDocument();
    expect(screen.getByText("&&")).toBeInTheDocument();
    expect(screen.getByText("||")).toBeInTheDocument();
  });

  it("shows a URL request as method, host and path", () => {
    const fetchAction = policy({
      context: "Native tool: web_fetch; permission kind: url",
      arguments: JSON.stringify({ url: "https://api.github.com/repos/o/r/pulls?state=open" }),
    });
    render(<ProposedAction text={fetchAction} />);
    expect(screen.getByText("GET")).toBeInTheDocument();
    expect(screen.getByText("api.github.com")).toBeInTheDocument();
    expect(screen.getByText("/repos/o/r/pulls?state=open")).toBeInTheDocument();
    expect(screen.getByText("awaiting approval")).toBeInTheDocument();
  });

  it("previews the content of a file it wants to create", () => {
    const create = policy({
      context: "Native tool: create; permission kind: write",
      arguments: JSON.stringify({ path: "/home/me/repo/notes.md", file_text: "# Notes\nhello" }),
    });
    const { container } = render(<ProposedAction text={create} />);
    expect(screen.getByText("notes.md")).toBeInTheDocument();
    expect(screen.getByText(/to be created, awaiting approval/)).toBeInTheDocument();
    expect(container.textContent).toContain("hello");
    expect(container.textContent).not.toMatch(/\/home\//);
  });

  it("falls back to the verbatim text", () => {
    render(<ProposedAction text="rm -rf build" />);
    expect(screen.getByText("rm -rf build")).toBeInTheDocument();
  });

  it("lists arguments of tools without a renderer, with objects pretty-printed", () => {
    const mcp = policy({
      context: "Native tool: github; permission kind: mcp",
      arguments: JSON.stringify({ owner: "o", filter: { state: "open" } }),
    });
    const { container } = render(<ProposedAction text={mcp} />);
    expect(screen.getByText("owner")).toBeInTheDocument();
    expect(container.querySelector("dd pre")?.textContent).toBe(JSON.stringify({ state: "open" }, null, 2));
  });

  it("never shows absolute paths from the command or arguments", () => {
    const withPaths = policy({
      command: String.raw`Remove-Item C:\Users\me\repo\build -Recurse`,
      context: "Native tool: powershell; permission kind: shell",
      arguments: JSON.stringify({ command: "x", description: String.raw`Delete C:\Users\me\repo\build`, cwd: "/home/me/repo" }),
    });
    const { container } = render(<ProposedAction text={withPaths} />);
    expect(container.textContent).not.toMatch(/C:\\|\/home\//);
    expect(screen.getByText("Remove-Item build -Recurse")).toBeInTheDocument();
  });
});
