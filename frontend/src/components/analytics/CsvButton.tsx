import { Download } from "lucide-react";
import { Tooltip } from "../ui/tooltip";

export function CsvButton({ onClick }: { onClick: () => void }) {
  return (
    <Tooltip content="Download this data as a CSV file">
      <button
        onClick={onClick}
        className="inline-flex items-center gap-1 rounded border border-border bg-background px-2 py-1 text-[0.6875rem] text-muted-foreground hover:text-foreground hover:bg-accent/50 transition-colors"
      >
        <Download size={10} />
        CSV
      </button>
    </Tooltip>
  );
}
