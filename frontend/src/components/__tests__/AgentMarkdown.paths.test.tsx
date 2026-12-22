import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";
import { AgentMarkdown } from "../AgentMarkdown";
import { WorktreeRootContext } from "../../lib/worktreeRootContext";

describe("AgentMarkdown path hiding", () => {
  it("shows worktree paths relative to the job and other absolute paths by name only", () => {
    const { container } = render(
      <WorktreeRootContext.Provider value={String.raw`C:\Users\me\repo`}>
        <AgentMarkdown content={String.raw`Updated C:\Users\me\repo\src\app.ts and read /home/me/notes/todo.md.`} />
      </WorktreeRootContext.Provider>,
    );
    expect(container.textContent).toContain("src/app.ts");
    expect(container.textContent).toContain("todo.md.");
    expect(container.textContent).not.toMatch(/C:\\|\/home\//);
  });
});
