import { useCallback, useEffect, useRef, useState } from 'react';
import type { ModelRegistrySummary } from '../../services/modelRegistry';
import { fetchRegistryCatalog, invalidateRegistryCatalog, useRegistryCatalog, type RegistryCatalogState } from './registryCatalog';

/** 复用 useRegistryCatalog 的首屏全量目录，并支持在重载/增删改后手动刷新同一份目录缓存。 */
export function useRefreshableRegistryCatalog(): RegistryCatalogState & { refresh: () => void } {
  const base = useRegistryCatalog();
  const [token, setToken] = useState(0);
  const [refreshed, setRefreshed] = useState<RegistryCatalogState | null>(null);
  const knownItemsRef = useRef<ModelRegistrySummary[] | null>(null);

  // 首屏目录到达后记为已知数据，刷新失败时用它兜底而不是清空成空目录；已有更新的成功数据时不回退。
  useEffect(() => {
    if (knownItemsRef.current === null && base.items.length > 0) knownItemsRef.current = base.items;
  }, [base.items]);

  useEffect(() => {
    if (token === 0) return undefined;
    let cancelled = false;
    setRefreshed({ items: knownItemsRef.current ?? [], loading: true, errorText: null });
    fetchRegistryCatalog()
      .then((items) => {
        if (cancelled) return;
        knownItemsRef.current = items;
        setRefreshed({ items, loading: false, errorText: null });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        // 失败时保留上次成功的 items 并给出本次失败提示；下一次成功刷新会把 errorText 清回 null，不会一次失败永久降级。
        setRefreshed({
          items: knownItemsRef.current ?? [],
          loading: false,
          errorText: (error as Error)?.message ?? '加载模型目录失败',
        });
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  const refresh = useCallback(() => {
    invalidateRegistryCatalog();
    setToken((value) => value + 1);
  }, []);

  return { ...(refreshed ?? base), refresh };
}
