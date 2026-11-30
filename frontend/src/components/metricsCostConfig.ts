import { createElement, type ComponentType, type ReactNode } from "react";
import { BarChart3, Zap } from "lucide-react";
import type { TelemetryData } from "./MetricsPanelTypes";
import { CopilotCostView, ClaudeCostView } from "./MetricsCostViews";

// ---------------------------------------------------------------------------
// SDK-specific cost rendering config
// ---------------------------------------------------------------------------

export interface SdkCostConfig {
  label: string;
  icon: ReactNode;
  CostView: ComponentType<{ data: TelemetryData }>;
  llmStatLabel: string;
  llmStatValue: (data: TelemetryData) => string;
  costTooltip: string;
  showTurnsColumn: boolean;
}

export const SDK_COST_CONFIG: Record<string, SdkCostConfig> = {
  copilot: {
    label: "Premium Requests",
    icon: createElement(Zap, { size: 12, className: "text-yellow-400" }),
    CostView: CopilotCostView,
    llmStatLabel: "LLM Calls",
    llmStatValue: (data) => String(data.llmCallCount ?? 0),
    costTooltip: "Verified USD only. Copilot native cost units are reported separately and are not converted.",
    showTurnsColumn: false,
  },
  claude: {
    label: "Cost",
    icon: createElement(BarChart3, { size: 12, className: "text-green-400" }),
    CostView: ClaudeCostView,
    llmStatLabel: "Turns",
    llmStatValue: (data) => String(data.agentMessages ?? 0),
    costTooltip: "Source-verified USD, not an inferred subscription charge. Estimates are reported separately.",
    showTurnsColumn: true,
  },
};

export const DEFAULT_COST_CONFIG: Omit<SdkCostConfig, "CostView"> = {
  label: "Cost",
  icon: createElement(BarChart3, { size: 12, className: "text-green-400" }),
  llmStatLabel: "LLM Calls",
  llmStatValue: (data) => String(data.llmCallCount ?? 0),
  costTooltip: "Source-verified USD for this job; unknown and estimated costs are excluded.",
  showTurnsColumn: false,
};
