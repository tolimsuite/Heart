import { useEffect, useState } from 'react';
import { listModelRegistry, type ModelRegistrySummary } from '../../services/modelRegistry';

let cachedCatalog: ModelRegistrySummary[] | null = null;
let inflight: Promise<ModelRegistrySummary[]> | null = null;
let catalogGeneration = 0;

// 递增代次并丢弃在途请求：invalidate 之前发出的请求完成时不得再写回缓存，否则刷新会重新缓存过期目录。
export function invalidateRegistryCatalog(): void {
  cachedCatalog = null;
  catalogGeneration += 1;
  inflight = null;
}

// 同一代次内的并发调用共享同一个在途请求；跨代次不复用，保证 invalidate 之后的调用一定发起新请求。
export async function fetchRegistryCatalog(): Promise<ModelRegistrySummary[]> {
  if (cachedCatalog) return cachedCatalog;
  if (inflight) return inflight;
  const requestGeneration = catalogGeneration;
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
    // 仅当代次未变才写回缓存：invalidate 之后才完成的结果属于失效数据，不能污染下一次读取。
    if (catalogGeneration === requestGeneration) cachedCatalog = all;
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
