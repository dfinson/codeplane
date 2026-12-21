import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { Toaster } from "sonner";
import { QueryClientProvider } from "@tanstack/react-query";
import { App } from "./App";
import { queryClient } from "./lib/queryClient";
import { useStore } from "./store";
import "./index.css";

// Register service worker for PWA + push notifications
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

// Expose the store for e2e test assertions.
(window as unknown as Record<string, unknown>)["__cpl__"] = { store: useStore };

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <TooltipPrimitive.Provider delayDuration={300}>
          <App />
          <Toaster position="top-right" theme="dark" richColors />
        </TooltipPrimitive.Provider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
