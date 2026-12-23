import { describe, it, expect } from "vitest";
import { splitShellStatements } from "./shellCommand";

describe("splitShellStatements", () => {
  it("splits top-level ;, && and || and keeps the joining operator", () => {
    expect(splitShellStatements("cd app; npm ci && npm test || echo failed")).toEqual([
      { operator: "", text: "cd app" },
      { operator: ";", text: "npm ci" },
      { operator: "&&", text: "npm test" },
      { operator: "||", text: "echo failed" },
    ]);
  });

  it("leaves separators inside quotes, groups and escapes alone", () => {
    expect(splitShellStatements(`echo "a; b" && echo 'c && d'`)).toHaveLength(2);
    expect(splitShellStatements("(cd a; make) && Get-Item { $_; 1 }")).toEqual([
      { operator: "", text: "(cd a; make)" },
      { operator: "&&", text: "Get-Item { $_; 1 }" },
    ]);
    expect(splitShellStatements("find . -exec rm {} \\;")).toHaveLength(1);
  });

  it("keeps single pipes and background & inside one statement", () => {
    expect(splitShellStatements("ls | wc -l & wait")).toEqual([{ operator: "", text: "ls | wc -l & wait" }]);
  });

  it("returns multi-line commands whole and empty commands as nothing", () => {
    expect(splitShellStatements("set -e\nnpm ci; npm test")).toHaveLength(1);
    expect(splitShellStatements("   ")).toEqual([]);
  });

  it("returns commands containing backticks whole", () => {
    const command = "echo `printf one; printf two` && echo done";
    expect(splitShellStatements(command)).toEqual([{ operator: "", text: command }]);
    expect(splitShellStatements("Write-Host a`; b; Get-Date")).toHaveLength(1);
  });

  it("treats everything after a word-initial # as comment text", () => {
    expect(splitShellStatements("printf visible # comment; printf HIDDEN")).toEqual([
      { operator: "", text: "printf visible # comment; printf HIDDEN" },
    ]);
    expect(splitShellStatements("cd a; make #x; rm -rf b")).toEqual([
      { operator: "", text: "cd a" },
      { operator: ";", text: "make #x; rm -rf b" },
    ]);
    expect(splitShellStatements("echo a#b; echo $#; ls")).toHaveLength(3);
    expect(splitShellStatements("Get-Date <# a; b #>; ls")).toHaveLength(1);
  });
});
