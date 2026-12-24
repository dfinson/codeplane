import { describe, it, expect } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { ProposedAction } from "../ProposedAction";
import { approvalQuestion, approvalTitle, parsePolicyAction } from "../../lib/policyAction";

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
  it("names exactly what the action touches", () => {
    expect(approvalTitle("The safety check could not gather enough evidence to clear this action on its own.", shell)).toBe("Run git push origin main?");
    expect(approvalTitle("x", policy({ context: "Native tool: github; permission kind: mcp" }))).toBe("Use the github tool?");
    expect(approvalTitle("x", policy({ context: "Native tool: report_intent; permission kind: custom-tool" }))).toBe("Use the report intent tool?");
    expect(approvalTitle("x", policy({
      context: "Native tool: view; permission kind: read",
      arguments: JSON.stringify({ path: "/home/me/repo/src/format.ts" }),
    }), "/home/me/repo")).toBe("Read src/format.ts?");
    expect(approvalTitle("x", policy({
      context: "Native tool: web_fetch; permission kind: url",
      arguments: JSON.stringify({ url: "https://api.github.com/repos/o/r?x=1" }),
    }))).toBe("Fetch api.github.com/repos/o/r?");
  });

  it("asks about the first line of a multi-line command", () => {
    const multi = policy({ command: "npm ci\nnpm test", context: "Native tool: bash; permission kind: shell" });
    expect(approvalQuestion("x", multi)).toMatchObject({ kind: "execute", verb: "Run", target: "npm ci …" });
  });

  it("names the pattern of a file or code search instead of asking to read a file", () => {
    expect(approvalTitle("x", policy({
      context: "Native tool: glob; permission kind: read",
      arguments: JSON.stringify({ pattern: "**/*.py" }),
    }))).toBe("Find files matching **/*.py?");
    expect(approvalTitle("x", policy({
      context: "Native tool: grep; permission kind: read",
      arguments: JSON.stringify({ pattern: "def main", path: "/home/me/repo/src" }),
    }), "/home/me/repo")).toBe(`Search the code for "def main"?`);
  });

  it("names the tool a tool lookup searches for", () => {
    expect(approvalTitle("x", policy({
      context: "Native tool: tool_search_tool; permission kind: custom-tool",
      arguments: JSON.stringify({ pattern: "manage_todo_list" }),
    }))).toBe(`Look up the agent tool "manage_todo_list"?`);
  });

  it("calls a directory read a folder, by name only", () => {
    expect(approvalTitle("x", policy({
      context: "Native tool: view; permission kind: read",
      arguments: JSON.stringify({ path: String.raw`C:\work\demo-repos\ledger-api` }),
    }))).toBe("Look inside the ledger-api folder?");
    expect(approvalTitle("x", policy({
      context: "Native tool: view; permission kind: read",
      arguments: JSON.stringify({ path: "/home/me/repo/Makefile" }),
    }), "/home/me/repo")).toBe("Read Makefile?");
  });

  it("keeps the description for anything else", () => {
    expect(approvalTitle("Delete the build folder", "rm -rf build")).toBe("Delete the build folder");
  });
});

describe("ProposedAction", () => {
  it("renders a shell approval like the job feed's tool step, with the raw record collapsed", () => {
    render(<ProposedAction text={shell} />);
    expect(screen.getByText("Run command")).toBeInTheDocument();
    expect(screen.queryByText("powershell")).not.toBeInTheDocument();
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

  it("shows the outcome instead of awaiting approval once the decision is resolved", () => {
    render(<ProposedAction text={shell} resolution="approved" />);
    expect(screen.getByText("approved")).toBeInTheDocument();
    expect(screen.queryByText("awaiting approval")).not.toBeInTheDocument();
    expect(screen.getByText("Why it asked:")).toBeInTheDocument();
  });

  it("previews the content of a file it wants to create", () => {
    const create = policy({
      context: "Native tool: create; permission kind: write",
      arguments: JSON.stringify({ path: "/home/me/repo/notes.md", file_text: "# Notes\nhello" }),
    });
    const { container } = render(<ProposedAction text={create} />);
    expect(screen.getByText("notes.md")).toBeInTheDocument();
    expect(screen.getByText("Create file")).toBeInTheDocument();
    expect(screen.getByText("2 lines")).toBeInTheDocument();
    expect(container.textContent).toContain("hello");
    const preview = container.firstElementChild!.cloneNode(true) as HTMLElement;
    preview.querySelector("details")?.remove();
    expect(preview.textContent).not.toMatch(/\/home\//);
  });

  it("names the file and line range a read wants", () => {
    const read = policy({
      context: "Native tool: view; permission kind: read",
      arguments: JSON.stringify({ path: "src/lib/format.ts", view_range: [10, 40] }),
    });
    render(<ProposedAction text={read} />);
    expect(screen.getByText("Read file")).toBeInTheDocument();
    expect(screen.getByText("src/lib/format.ts")).toBeInTheDocument();
    expect(screen.getByText("lines 10-40")).toBeInTheDocument();
  });

  it("uses the given workspace root when the job is not loaded", () => {
    const read = policy({
      context: "Native tool: view; permission kind: read",
      arguments: JSON.stringify({ path: "/w/j1/src/format.ts" }),
    });
    render(<ProposedAction text={read} jobId="not-loaded" worktreeRoot="/w/j1" />);
    expect(screen.getByText("src/format.ts")).toBeInTheDocument();
  });

  it("falls back to the verbatim text", () => {
    render(<ProposedAction text="rm -rf build" />);
    expect(screen.getByText("rm -rf build")).toBeInTheDocument();
  });

  it("renders a glob approval as a search with its pattern", () => {
    const glob = policy({
      context: "Native tool: glob; permission kind: read",
      arguments: JSON.stringify({ pattern: "**/*.py" }),
    });
    render(<ProposedAction text={glob} />);
    expect(screen.getByText("Search")).toBeInTheDocument();
    expect(screen.getByText("**/*.py")).toBeInTheDocument();
    expect(screen.queryByText("Read file")).not.toBeInTheDocument();
  });

  it("labels a tool lookup in words, not by its identifier", () => {
    const lookup = policy({
      context: "Native tool: tool_search_tool; permission kind: custom-tool",
      arguments: JSON.stringify({ pattern: "manage_todo_list" }),
    });
    render(<ProposedAction text={lookup} />);
    expect(screen.getByText("Tool lookup")).toBeInTheDocument();
    expect(screen.queryByText("tool_search_tool")).not.toBeInTheDocument();
  });

  it("lists arguments of tools without a renderer as a table, nesting objects instead of printing JSON", () => {
    const mcp = policy({
      context: "Native tool: github; permission kind: mcp",
      arguments: JSON.stringify({ owner: "o", filter: { state: "open" } }),
    });
    const { container } = render(<ProposedAction text={mcp} />);
    expect(screen.getByRole("rowheader", { name: "owner" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "state" })).toBeInTheDocument();
    expect(screen.getByText("open")).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/[{}"]/);
  });

  it("builds the technical details table only when opened, without raw JSON or absolute paths", () => {
    const withPaths = policy({
      command: "x",
      context: "Native tool: powershell; permission kind: shell",
      arguments: JSON.stringify({ command: "x", cwd: "/home/me/repo" }),
    });
    const { container } = render(<ProposedAction text={withPaths} jobId="j" worktreeRoot="/home/me/repo" />);
    const details = container.querySelector("details")!;
    expect(details.querySelector("table")).toBeNull();
    details.open = true;
    fireEvent(details, new Event("toggle"));
    const table = details.querySelector("table")!;
    expect(table).not.toBeNull();
    expect(within(details).getByRole("rowheader", { name: "reason code" })).toBeInTheDocument();
    expect(table.textContent).not.toMatch(/[{}]|\/home\//);
  });

  it("shortens paths everywhere on screen and keeps the exact request in tooltips", () => {
    const withPaths = policy({
      command: String.raw`Remove-Item C:\Users\me\repo\build -Recurse`,
      context: "Native tool: powershell; permission kind: shell",
      arguments: JSON.stringify({ command: "x", description: String.raw`Delete C:\Users\me\repo\build`, cwd: "/home/me/repo" }),
    });
    const { container } = render(<ProposedAction text={withPaths} />);
    const details = container.querySelector("details")!;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(container.textContent).not.toMatch(/C:\\|\/home\//);
    const matches = screen.getAllByText("Remove-Item build -Recurse");
    expect(matches).toHaveLength(2);
    const [shortened, inTable] = matches as [HTMLElement, HTMLElement];
    expect(shortened.closest("[title]")).toHaveAttribute("title", String.raw`Remove-Item C:\Users\me\repo\build -Recurse`);
    expect(details).toContainElement(inTable);
    expect(inTable).toHaveAttribute("title", String.raw`Remove-Item C:\Users\me\repo\build -Recurse`);
    expect(within(details).getByText("repo")).toHaveAttribute("title", "/home/me/repo");
    expect(screen.getAllByText("Delete build")[0]).toHaveAttribute("title", String.raw`Delete C:\Users\me\repo\build`);
  });

  it("shows a deletion edit whose replacement text is empty", () => {
    const deletion = policy({
      context: "Native tool: edit; permission kind: write",
      arguments: JSON.stringify({ path: "src/app.ts", old_str: "const unused = 1;", new_str: "" }),
    });
    const { container } = render(<ProposedAction text={deletion} />);
    expect(screen.getByText("Edit file")).toBeInTheDocument();
    const preview = container.firstElementChild!.cloneNode(true) as HTMLElement;
    preview.querySelector("details")?.remove();
    expect(preview.textContent).toContain("const unused = 1;");
  });

  it("keeps the exact text of an unparsed action in the tooltip only", () => {
    const { container } = render(<ProposedAction text="rm -rf /home/me/important/build" />);
    const pre = container.querySelector("pre")!;
    expect(pre).toHaveAttribute("title", "rm -rf /home/me/important/build");
    expect(container.textContent).not.toContain("/home/");
  });
});
