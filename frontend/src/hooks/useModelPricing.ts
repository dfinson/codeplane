import { useState, useEffect } from "react";
import { fetchModelPricing, type ModelPricing } from "../api/client";

// ---------------------------------------------------------------------------
// useModelPricing hook — shared pricing cache
// ---------------------------------------------------------------------------

const _pricingCache = new Map<string, ModelPricing | null>();
const _pricingInflight = new Map<string, Promise<ModelPricing | null>>();

export function useModelPricing(model: string | undefined): ModelPricing | null {
  const [pricing, setPricing] = useState<ModelPricing | null>(null);

  useEffect(() => {
    if (!model) return;

    if (_pricingCache.has(model)) {
      setPricing(_pricingCache.get(model) ?? null);
      return;
    }

    let promise = _pricingInflight.get(model);
    if (!promise) {
      promise = fetchModelPricing([model])
        .then((res) => {
          const entry = res[model] ?? null;
          _pricingCache.set(model, entry);
          return entry;
        })
        .catch(() => {
          _pricingCache.set(model, null);
          return null;
        })
        .finally(() => _pricingInflight.delete(model));
      _pricingInflight.set(model, promise);
    }

    let cancelled = false;
    promise.then((entry) => { if (!cancelled) setPricing(entry); });
    return () => { cancelled = true; };
  }, [model]);

  return pricing;
}
