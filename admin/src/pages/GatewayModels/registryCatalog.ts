import { useEffect, useState } from 'react';
import { listModelRegistry, type ModelRegistrySummary } from '../../services/modelRegistry';

let cachedCatalog: ModelRegistrySummary[] | null = null;
let inflight: Promise<ModelRegistrySummary[]> | null = null;

/** Clear the cache after creating/editing/deleting registry entries so selectors stay fresh. */
export function invalidateRegistryCatalog(): void {
  cachedCatalog = null;
}

/** Load the real registry catalog (list API, page_size=200; loops only if total exceeds one page). */
export async function fetchRegistryCatalog(): Promise<ModelRegistrySummary[]> {
  if (cachedCatalog) return cachedCatalog;
  if (inflight) return inflight;
  const request = (async () => {
    const all: ModelRegistrySummary[] = [];
    let page = 1;
    let total = 0;
    do {
      const result = await listModelRegistry({ page, page_size: 200 });
      const items = result.items ?? [];
      all.push(...items);
      total = result.total ?? items.length;
      page += 1;
      if (items.length === 0) break;
    } while (all.length < total && page <= 20);
    cachedCatalog = all;
    return all;
  })();
  inflight = request;
  try {
    return await request;
  } finally {
    if (inflight === request) inflight = null;
  }
}

export interface RegistryCatalogState {
  items: ModelRegistrySummary[];
  loading: boolean;
  errorText: string | null;
}

export function useRegistryCatalog(enabled = true): RegistryCatalogState {
  const [items, setItems] = useState<ModelRegistrySummary[]>(cachedCatalog ?? []);
  const [loading, setLoading] = useState<boolean>(enabled && !cachedCatalog);
  const [errorText, setErrorText] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) return undefined;
    let cancelled = false;
    setLoading(true);
    setErrorText(null);
    fetchRegistryCatalog()
      .then((list) => {
        if (!cancelled) setItems(list);
      })
      .catch((error: unknown) => {
        if (!cancelled) setErrorText((error as Error)?.message ?? '加载 registry 模板列表失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [enabled]);

  return { items, loading, errorText };
}

export function uniqueProviders(items: ModelRegistrySummary[]): string[] {
  return Array.from(new Set(items.map((item) => String(item.provider ?? '').trim()).filter(Boolean))).sort();
}

export function uniqueVendors(items: ModelRegistrySummary[]): string[] {
  return Array.from(new Set(items.map((item) => String(item.vendor ?? '').trim()).filter(Boolean))).sort();
}

export function registryTemplateOptions(items: ModelRegistrySummary[]): { value: string; label: string }[] {
  return items.map((item) => ({
    value: item.route_key,
    label: `${item.route_key} · ${item.provider}/${item.vendor ?? '-'} · ${item.display_name || item.model_name}`,
  }));
}
