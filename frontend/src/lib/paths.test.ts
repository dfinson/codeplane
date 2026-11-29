import { describe, expect, it } from "vitest";
import { diffPathsMatch } from "./paths";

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
