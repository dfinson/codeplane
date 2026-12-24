import { hideAbsolutePaths } from "../lib/pathDisplay";

type Row = Record<string, unknown>;

function isRecord(value: unknown): value is Row {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Field names as words: "reason_code" -> "reason code", "binding_sha256" -> "binding sha256". */
function label(key: string): string {
  return key.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").trim();
}

/** Strings holding a JSON object or array (tool arguments arrive that way) render as structure, not as escaped text. */
export function expandJson(value: unknown): unknown {
  if (typeof value === "string") {
    const text = value.trim();
    if ((text.startsWith("{") && text.endsWith("}")) || (text.startsWith("[") && text.endsWith("]"))) {
      try {
        return expandJson(JSON.parse(text));
      } catch {
        return value;
      }
    }
    return value;
  }
  if (Array.isArray(value)) return value.map(expandJson);
  if (isRecord(value)) return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, expandJson(v)]));
  return value;
}

function Scalar({ value, root }: { value: unknown; root: string | null }) {
  if (value === null || value === undefined || value === "") return <span className="text-muted-foreground/70">none</span>;
  if (typeof value === "boolean") return <span>{value ? "yes" : "no"}</span>;
  const text = hideAbsolutePaths(String(value), root);
  return text.includes("\n")
    ? <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono">{text}</pre>
    : <span className="break-words font-mono" title={String(value)}>{text}</span>;
}

function Value({ value, root, depth }: { value: unknown; root: string | null; depth: number }) {
  if (isRecord(value)) return <DataTable data={value} root={root} depth={depth + 1} />;
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="text-muted-foreground/70">none</span>;
    if (value.every(isRecord)) return <RecordList rows={value} root={root} depth={depth + 1} />;
    return (
      <ul className="list-disc space-y-0.5 pl-4">
        {value.map((item, i) => <li key={i}><Value value={item} root={root} depth={depth + 1} /></li>)}
      </ul>
    );
  }
  return <Scalar value={value} root={root} />;
}

/** A list of objects as one table with a column per field. */
function RecordList({ rows, root, depth }: { rows: Row[]; root: string | null; depth: number }) {
  const columns = [...new Set(rows.flatMap((row) => Object.keys(row)))];
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full border-collapse text-left">
        <thead>
          <tr>{columns.map((c) => <th key={c} scope="col" className="border-b border-border/40 px-2 py-1 font-medium text-muted-foreground">{label(c)}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="align-top">
              {columns.map((c) => <td key={c} className="border-b border-border/20 px-2 py-1"><Value value={row[c]} root={root} depth={depth} /></td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * Structured data as a readable table instead of raw JSON: one row per field,
 * nested objects as nested tables, lists of objects as column tables, lists of
 * values as bullets. Absolute paths are shown worktree-relative.
 */
export function DataTable({ data, root = null, depth = 0 }: { data: Row; root?: string | null; depth?: number }) {
  const entries = Object.entries(data);
  if (entries.length === 0) return <span className="text-muted-foreground/70">none</span>;
  return (
    <table className={depth === 0 ? "w-full border-collapse text-left" : "w-full border-collapse text-left rounded bg-black/10"}>
      <tbody>
        {entries.map(([key, value]) => (
          <tr key={key} className="align-top">
            <th scope="row" className="w-px whitespace-nowrap border-b border-border/20 py-1 pl-2 pr-3 font-normal text-muted-foreground">{label(key)}</th>
            <td className="min-w-0 border-b border-border/20 py-1 pr-2 text-foreground/85"><Value value={value} root={root} depth={depth} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
