import { useEffect, useState } from "react";
import { useStore, selectConnectionStatus } from "../store";
import { DotBadge } from "./ui/badge";
import { Tooltip } from "./ui/tooltip";

function useBrowserOnline(): boolean {
  const [online, setOnline] = useState(() => typeof navigator === "undefined" || navigator.onLine !== false);
  useEffect(() => {
    const update = () => setOnline(navigator.onLine !== false);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, []);
  return online;
}

export function ConnectionStatusIndicator() {
  const streamStatus = useStore(selectConnectionStatus);
  const online = useBrowserOnline();
  // The SSE client can take a while to notice a dropped network, so trust the browser's offline signal.
  const status = online ? streamStatus : "disconnected";
  const color = status === "connected" ? "green" : status === "disconnected" ? "red" : "yellow";
  const label =
    !online ? "Offline"
    : status === "connecting" ? "Connecting\u2026"
    : status === "reconnecting" ? "Reconnecting\u2026"
    : status === "connected" ? "Connected"
    : "Disconnected";
  const tip =
    !online ? "Your device is offline — updates resume when the network returns"
    : status === "connected" ? "Live event stream is active — updates arrive in real time"
    : status === "connecting" ? "Establishing the live event stream…"
    : status === "reconnecting" ? "Connection lost — attempting to reconnect…"
    : "Live event stream is down — updates may be stale";
  return (
    <Tooltip content={tip}>
      <DotBadge color={color} aria-live="polite" aria-label={`Connection status: ${label}`}>
        {label}
      </DotBadge>
    </Tooltip>
  );
}
