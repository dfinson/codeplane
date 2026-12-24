import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { CatalogHook, CatalogItem } from "../../api/types";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({ decideCatalogHook: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { decideCatalogHook } from "../../api/client";
import { CatalogHookApprovals } from "../CatalogHookApprovals";

function hook(overrides: Partial<CatalogHook> = {}): CatalogHook {
  return {
    key: "pre-1", event: "PreToolUse", matcher: "Bash", command: "./lint.sh",
    impact: "Runs ./lint.sh before every Bash tool call", decision: "pending", ...overrides,
  } as CatalogHook;
}

function item(overrides: Partial<CatalogItem> = {}): CatalogItem {
  return {
    id: "item-1", sourceId: "s", sourceName: "acme", sourceKind: "claude_marketplace", sourceAllowlisted: true,
    kind: "plugin", name: "linter", description: "", sdks: ["claude"], installed: true, contentSha: "abc",
    capabilities: {}, hooks: [hook()], files: [], trust: "approved", updatedAt: "2026-01-01T00:00:00Z", ...overrides,
  } as CatalogItem;
}

beforeEach(() => {
  vi.mocked(decideCatalogHook).mockReset().mockResolvedValue(undefined as never);
});

describe("CatalogHookApprovals", () => {
  it("describes each hook in plain words and records one decision per hook", async () => {
    renderWithQuery(<CatalogHookApprovals item={item({ hooks: [hook(), hook({ key: "stop-1", event: "Stop", matcher: "", command: "notify", impact: "Sends a notification" })] })} />);

    const first = screen.getByTestId("hook-pre-1");
    expect(first).toHaveTextContent("Runs ./lint.sh before every Bash tool call");
    expect(first).toHaveTextContent("On PreToolUse, for tools matching Bash");
    expect(first).toHaveTextContent("Needs your decision");
    expect(screen.getByTestId("hook-stop-1")).toHaveTextContent("On Stop, every time");

    fireEvent.click(within(first).getByRole("button", { name: "Allow this hook" }));
    await waitFor(() => expect(decideCatalogHook).toHaveBeenCalledWith("item-1", "pre-1", true, "abc"));
    fireEvent.click(within(screen.getByTestId("hook-stop-1")).getByRole("button", { name: "Deny" }));
    await waitFor(() => expect(decideCatalogHook).toHaveBeenCalledWith("item-1", "stop-1", false, "abc"));
    expect(decideCatalogHook).toHaveBeenCalledTimes(2);
  });

  it("explains a re-decision after the content changed", () => {
    renderWithQuery(<CatalogHookApprovals item={item({ hooks: [hook({ previousDecision: "approved" })] })} />);
    expect(screen.getByTestId("hook-pre-1")).toHaveTextContent("You allowed an earlier version");
  });

  it("disables decisions until the item is installed", () => {
    renderWithQuery(<CatalogHookApprovals item={item({ contentSha: null, installed: false })} />);
    expect(screen.getByText("Install the item to decide on its hooks.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Allow this hook" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Deny" })).toBeDisabled();
  });
});
