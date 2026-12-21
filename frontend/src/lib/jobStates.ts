/** Job states in which an agent session is still doing or awaiting work. */
export const LIVE_STATES: ReadonlySet<string> = new Set(["preparing", "queued", "running", "waiting_for_approval", "review"]);
