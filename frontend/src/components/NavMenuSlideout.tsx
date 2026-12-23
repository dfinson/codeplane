import { useState } from "react";
import { Menu } from "lucide-react";
import { Sheet } from "./ui/sheet";
import { Tooltip } from "./ui/tooltip";
import { cn } from "../lib/utils";
import { ScopeNav, type ScopeNavProps } from "./ScopeNav";

/** Phone navigation: the same scope list and views as the desktop sidebar, in a drawer. */
export function NavMenuSlideout(props: Omit<ScopeNavProps, "collapsed" | "onNavigate">) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Tooltip content="Menu">
        <button
          onClick={() => setOpen(true)}
          aria-label="Open navigation menu"
          aria-expanded={open}
          className={cn(
            "p-2.5 min-w-[44px] min-h-[44px] flex items-center justify-center rounded-md transition-colors",
            open ? "text-foreground bg-accent" : "text-muted-foreground hover:text-foreground hover:bg-accent",
          )}
        >
          <Menu size={16} />
        </button>
      </Tooltip>
      <Sheet open={open} onClose={() => setOpen(false)} title="Navigation">
        <ScopeNav {...props} onNavigate={() => setOpen(false)} />
      </Sheet>
    </>
  );
}
