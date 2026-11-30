import { Tooltip } from "../ui/tooltip";
import { type AnalyticsTools } from "../../api/client";
import { formatDuration } from "./helpers";
import { toolDescriptions } from "./toolDescriptions";

// ---------------------------------------------------------------------------
// Tool Health
// ---------------------------------------------------------------------------

export function ToolHealth({ tools }: { tools: AnalyticsTools["tools"] }) {
  if (!tools.length) return <p className="text-muted-foreground text-sm">No tool data yet.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead>
          <tr className="text-muted-foreground border-b border-border">
            <th className="text-left py-1.5 px-2 font-medium">Tool</th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="Total number of times this tool was called"><span className="cursor-help border-b border-dotted border-muted-foreground/50">Calls</span></Tooltip>
            </th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="Number of calls with a reported failure; unknown outcomes are excluded"><span className="cursor-help border-b border-dotted border-muted-foreground/50">Errors</span></Tooltip>
            </th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="Percentage of calls with known outcomes that completed without errors"><span className="cursor-help border-b border-dotted border-muted-foreground/50">Success</span></Tooltip>
            </th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="Average time per call"><span className="cursor-help border-b border-dotted border-muted-foreground/50">Avg Time</span></Tooltip>
            </th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="Median (50th percentile) latency"><span className="cursor-help border-b border-dotted border-muted-foreground/50">p50</span></Tooltip>
            </th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="95th percentile latency"><span className="cursor-help border-b border-dotted border-muted-foreground/50">p95</span></Tooltip>
            </th>
            <th className="text-right py-1.5 px-2 font-medium">
              <Tooltip content="Total cumulative time spent in this tool"><span className="cursor-help border-b border-dotted border-muted-foreground/50">Total Time</span></Tooltip>
            </th>
          </tr>
        </thead>
        <tbody>
          {tools.map((t, i) => {
            const failures = t.failureCount;
            const knownCount = t.count - t.unknownCount;
            const successRate = knownCount > 0 ? ((knownCount - failures) / knownCount * 100) : null;
            const desc = toolDescriptions[t.name];
            return (
              <tr key={i} className="border-b border-border/50 hover:bg-accent/30">
                <td className="py-1.5 px-2 font-mono">
                  {desc ? <Tooltip content={desc}><span className="cursor-help border-b border-dotted border-muted-foreground/50">{t.name}</span></Tooltip> : t.name}
                </td>
                <td className="text-right py-1.5 px-2">
                  {t.count}
                  {t.unknownCount > 0 && <span className="text-muted-foreground"> ({t.unknownCount} unknown)</span>}
                </td>
                <td className="text-right py-1.5 px-2">
                  {knownCount === 0
                    ? <span className="text-muted-foreground">Unknown</span>
                    : failures ? <span className="text-red-400">{failures}</span> : <span className="text-muted-foreground">0</span>}
                </td>
                <td className="text-right py-1.5 px-2">
                  <span className={successRate === null ? "text-muted-foreground" : successRate >= 95 ? "text-green-400" : successRate >= 80 ? "text-yellow-400" : "text-red-400"}>
                    {successRate === null ? "Unknown" : `${successRate.toFixed(0)}%`}
                  </span>
                </td>
                <td className="text-right py-1.5 px-2">{formatDuration(Number(t.avgDurationMs) || 0)}</td>
                <td className="text-right py-1.5 px-2">{formatDuration(Number(t.p50DurationMs) || 0)}</td>
                <td className="text-right py-1.5 px-2">{formatDuration(Number(t.p95DurationMs) || 0)}</td>
                <td className="text-right py-1.5 px-2">{formatDuration(Number(t.totalDurationMs) || 0)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
