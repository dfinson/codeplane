export interface ShellStatement {
  /** Operator joining this statement to the previous one; empty for the first. */
  operator: "" | ";" | "&&" | "||";
  text: string;
}

/**
 * Split a one-line shell command into its top-level statements, so a chain such as
 * `cd app; npm ci && npm test` reads as one step per line. Separators inside quotes,
 * subshells, script blocks and substitutions are left alone. Commands that already
 * span several lines are returned whole, since their author chose the layout, and so
 * are commands containing a backtick, which is a substitution in Bash but an escape in
 * PowerShell, or a PowerShell block comment. A `#` that starts a word begins a comment
 * running to the end of the line, so nothing after it is split.
 */
export function splitShellStatements(command: string): ShellStatement[] {
  const source = command.trim();
  if (!source || source.includes("\n") || source.includes("`") || source.includes("<#")) {
    return source ? [{ operator: "", text: source }] : [];
  }
  const statements: ShellStatement[] = [];
  let operator: ShellStatement["operator"] = "";
  let start = 0;
  let depth = 0;
  let quote: string | null = null;
  const push = (end: number, next: ShellStatement["operator"], skip: number) => {
    const text = source.slice(start, end).trim();
    if (text) statements.push({ operator: statements.length ? operator : "", text });
    operator = next;
    start = end + skip;
  };
  for (let i = 0; i < source.length; i++) {
    const ch = source[i];
    if (quote) {
      if (ch === "\\" && quote === '"') i++;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === "\\") { i++; continue; }
    if (ch === "'" || ch === '"') { quote = ch; continue; }
    if (ch === "#" && (i === 0 || /[\s;&|(){}]/.test(source.charAt(i - 1)))) break;
    if (ch === "(" || ch === "{" || ch === "[") { depth++; continue; }
    if (ch === ")" || ch === "}" || ch === "]") { depth = Math.max(0, depth - 1); continue; }
    if (depth > 0) continue;
    if (ch === ";") push(i, ";", 1);
    else if ((ch === "&" || ch === "|") && source[i + 1] === ch) {
      push(i, ch === "&" ? "&&" : "||", 2);
      i++;
    }
  }
  push(source.length, "", 0);
  return statements;
}
