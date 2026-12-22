import { createContext } from "react";

/** Worktree root of the job whose content is being rendered, used to shorten paths. */
export const WorktreeRootContext = createContext<string | null>(null);
