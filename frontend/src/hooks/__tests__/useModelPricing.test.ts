import { describe, expect, it, vi } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";

vi.mock("../../api/client", () => ({ fetchModelPricing: vi.fn() }));

import { fetchModelPricing } from "../../api/client";
import { useModelPricing } from "../useModelPricing";

describe("useModelPricing", () => {
  it("retries a model after a failed pricing fetch instead of caching the failure", async () => {
    const pricing = { inputPerMillion: 1, outputPerMillion: 2 };
    vi.mocked(fetchModelPricing)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ "retry-model": pricing } as never);

    const first = renderHook(() => useModelPricing("retry-model"));
    await waitFor(() => expect(fetchModelPricing).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(first.result.current).toBeNull();
    first.unmount();

    const second = renderHook(() => useModelPricing("retry-model"));
    await waitFor(() => expect(second.result.current).toEqual(pricing));
    expect(fetchModelPricing).toHaveBeenCalledTimes(2);
    second.unmount();
  });
});
