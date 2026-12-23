import { describe, expect, it } from "vitest";
import {
  displayPath,
  hideAbsolutePaths,
  hideAbsolutePathsDeep,
  repositoryRelativePath,
  hideWorktreeRoot,
  splitAbsolutePaths,
} from "./pathDisplay";

describe("displayPath", () => {
  it("shows repository-relative paths inside the worktree and the leaf name otherwise", () => {
    expect(displayPath(String.raw`C:\repo\src\main.ts`, String.raw`C:\repo`)).toBe("src/main.ts");
    expect(displayPath("/home/me/other/notes.md", "/home/me/repo")).toBe("notes.md");
    expect(displayPath("/home/me/repo", "/home/me/repo")).toBe("repo");
  });
});

describe("hideAbsolutePaths", () => {
  it("rewrites Windows, JSON-escaped and POSIX paths without touching URLs or API routes", () => {
    const text = [
      String.raw`Edit C:\Users\me\repo\src\a.ts.`,
      String.raw`{"path":"C:\\Users\\me\\elsewhere\\b.py"}`,
      "cat /home/me/secret/c.txt",
      "see https://example.com/home/docs and GET /api/jobs/12",
      "run `/tmp/build/out.log`",
    ].join("\n");
    expect(hideAbsolutePaths(text, String.raw`C:\Users\me\repo`)).toBe([
      "Edit src/a.ts.",
      `{"path":"b.py"}`,
      "cat c.txt",
      "see https://example.com/home/docs and GET /api/jobs/12",
      "run `out.log`",
    ].join("\n"));
  });

  it("rewrites the job's own worktree even under an unlisted root", () => {
    expect(hideAbsolutePaths("wrote /srvx/jobs/42/src/app.py", "/srvx/jobs/42")).toBe("wrote src/app.py");
  });
});

describe("hideAbsolutePathsDeep", () => {
  it("sanitizes strings nested in objects and arrays", () => {
    expect(hideAbsolutePathsDeep({ cmd: "ls /home/me/repo/src", args: ["/home/me/x.txt", 3] }, "/home/me/repo"))
      .toEqual({ cmd: "ls src", args: ["x.txt", 3] });
  });
});

describe("repositoryRelativePath", () => {
  it("returns Windows repository-relative paths without a leading slash", () => {
    expect(repositoryRelativePath(
      String.raw`C:\Users\david\.codeplane-worktrees\codeplane\audit\backend\api\jobs.py`,
      String.raw`C:\Users\david\.codeplane-worktrees\codeplane\audit`,
    )).toBe("backend/api/jobs.py");
  });

  it("compares Windows roots case-insensitively and enforces a path boundary", () => {
    expect(repositoryRelativePath(
      String.raw`c:\REPO\src\main.ts`,
      String.raw`C:\repo`,
    )).toBe("src/main.ts");
    expect(repositoryRelativePath(
      String.raw`C:\repository\src\main.ts`,
      String.raw`C:\repo`,
    )).toBeNull();
  });

  it("handles POSIX paths and rejects paths outside the worktree", () => {
    expect(repositoryRelativePath("/work/job/src/main.py", "/work/job")).toBe("src/main.py");
    expect(repositoryRelativePath("/work/other/main.py", "/work/job")).toBeNull();
  });

  it("handles UNC paths case-insensitively without losing their boundary", () => {
    expect(repositoryRelativePath(
      String.raw`\\SERVER\Share\repo\src\main.ts`,
      String.raw`\\server\share\repo`,
    )).toBe("src/main.ts");
    expect(repositoryRelativePath(
      String.raw`\\server\share\repository\src\main.ts`,
      String.raw`\\server\share\repo`,
    )).toBeNull();
  });

  it("rejects traversal and absolute paths when no worktree root is known", () => {
    expect(repositoryRelativePath("../secret.txt", "/work/job")).toBeNull();
    expect(repositoryRelativePath("/work/job/src/main.py")).toBeNull();
  });

  it("keeps already-relative repository paths intact", () => {
    expect(repositoryRelativePath("src/components/App.tsx", "/work/job")).toBe("src/components/App.tsx");
  });
});

describe("hideWorktreeRoot", () => {
  it("rewrites paths under the worktree and leaves every other path verbatim", () => {
    expect(hideWorktreeRoot(
      String.raw`Get-Content C:\repo\src\main.ts`,
      String.raw`C:\repo`,
    )).toBe("Get-Content src/main.ts");
    expect(hideWorktreeRoot(
      String.raw`Get-Content C:\repository\src\main.ts`,
      String.raw`C:\repo`,
    )).toBe(String.raw`Get-Content C:\repository\src\main.ts`);
    expect(hideWorktreeRoot("#!/usr/bin/env node\nimport '/home/me/repo/lib/a.js'", "/home/me/repo"))
      .toBe("#!/usr/bin/env node\nimport 'lib/a.js'");
  });

  it("leaves a matching substring inside a URL untouched", () => {
    const text = "[source](https://example.com/workspace/repo/src/app.ts)";
    expect(hideWorktreeRoot(text, "/workspace/repo")).toBe(text);
    expect(hideAbsolutePaths(text, "/workspace/repo")).toBe(text);
  });
});

describe("splitAbsolutePaths", () => {
  it("returns shortened paths with their verbatim originals", () => {
    expect(splitAbsolutePaths("read /work/job/src/a.ts and /etc/hosts.", "/work/job")).toEqual([
      { text: "read " },
      { text: "src/a.ts", raw: "/work/job/src/a.ts" },
      { text: " and " },
      { text: "hosts", raw: "/etc/hosts" },
      { text: "." },
    ]);
    expect(splitAbsolutePaths("no paths here")).toEqual([{ text: "no paths here" }]);
  });
});
