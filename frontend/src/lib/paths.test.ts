import { describe, expect, it } from "vitest";
import { diffPathsMatch, findDiffPath } from "./paths";

describe("diffPathsMatch", () => {
  it("matches identical paths and Windows separators", () => {
    expect(diffPathsMatch("src/app.ts", "src/app.ts")).toBe(true);
    expect(diffPathsMatch(String.raw`src\app.ts`, "src/app.ts")).toBe(true);
  });

  it("matches a repository-relative path against a prefixed path in either order", () => {
    expect(diffPathsMatch("/repo/src/app.ts", "src/app.ts")).toBe(true);
    expect(diffPathsMatch("src/app.ts", "/repo/src/app.ts")).toBe(true);
  });

  it("requires a path boundary", () => {
    expect(diffPathsMatch("src/myapp.ts", "app.ts")).toBe(false);
    expect(diffPathsMatch("src/app.ts", "src/app.tsx")).toBe(false);
  });
});

describe("findDiffPath", () => {
  it("prefers an exact match over partial matches", () => {
    expect(findDiffPath(["pkg/a/index.ts", "index.ts", "pkg/b/index.ts"], "index.ts")).toEqual({ index: 1, ambiguous: false });
  });

  it("accepts a partial match only when it is unique", () => {
    expect(findDiffPath(["src/app.ts", "src/util.ts"], "/repo/src/app.ts")).toEqual({ index: 0, ambiguous: false });
    expect(findDiffPath(["pkg/a/index.ts", "pkg/b/index.ts"], "index.ts")).toEqual({ index: -1, ambiguous: true });
    expect(findDiffPath(["src/app.ts"], "src/other.ts")).toEqual({ index: -1, ambiguous: false });
  });

  it("prefers the partial match covering the most of an absolute path", () => {
    expect(findDiffPath(["package.json", "frontend/package.json"], "/work/job-1/frontend/package.json")).toEqual({ index: 1, ambiguous: false });
    expect(findDiffPath(["src/app.ts", "lib/app.ts"], "app.ts")).toEqual({ index: -1, ambiguous: true });
  });
});
