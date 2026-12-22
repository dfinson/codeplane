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

  it("keeps fenced code and link destinations verbatim and puts full prose paths in tooltips", () => {
    const { container } = render(
      <WorktreeRootContext.Provider value="/workspace/repo">
        <AgentMarkdown
          content={[
            "Edited /workspace/repo/src/app.ts and `/workspace/repo/ledger/money.py`.",
            "",
            "[settings](/app/settings) and [source](https://example.com/workspace/repo/src/app.ts)",
            "",
            "```bash",
            "cat /etc/hosts",
            "```",
          ].join("\n")}
        />
      </WorktreeRootContext.Provider>,
    );
    expect(container.querySelector("pre")?.textContent).toContain("cat /etc/hosts");
    const hrefs = Array.from(container.querySelectorAll("a")).map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(["/app/settings", "https://example.com/workspace/repo/src/app.ts"]);
    const prose = container.querySelector("p")!;
    expect(prose.textContent).toBe("Edited src/app.ts and ledger/money.py.");
    expect(prose.querySelector('[title="/workspace/repo/src/app.ts"]')?.textContent).toBe("src/app.ts");
    expect(prose.querySelector('code[title="/workspace/repo/ledger/money.py"]')?.textContent).toBe("ledger/money.py");
  });
});
