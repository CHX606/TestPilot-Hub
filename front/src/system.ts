import { useCallback, useEffect, useState } from 'react';
import type { SystemItem } from './api';
import { hubApi } from './api';
import type { View } from './guideSteps';
import { DEFAULT_SYSTEM, pickSystem, systemId } from './systemId';

/** 切过去以后停在哪一页、打开什么、说句什么 */
export interface Arrive {
  view: View;
  suiteId?: string;
  note?: string;
  tone?: 'ok' | 'danger';
}

/** 存过的系统，和这个页面正在看哪一个。每个浏览器各切各的，不影响同事。 */
export function useSystems(signedIn: boolean) {
  const [items, setItems] = useState<SystemItem[] | null>(null);
  const [current, setCurrent] = useState(systemId);
  const [arrive, setArrive] = useState<Arrive>({ view: 'bugs' });

  const reload = useCallback(async () => {
    try {
      const got = (await hubApi.systems()).items ?? [];
      if (got.length && !got.some((x) => x.id === systemId())) pickSystem(DEFAULT_SYSTEM); // 上次看的那个已经被删了
      setItems(got);
      setCurrent(systemId());
    } catch {
      setItems((x) => x ?? []); // 连不上时照样进页面，由页面说清楚
    }
  }, []);
  useEffect(() => {
    if (signedIn) void reload();
  }, [signedIn, reload]);

  const switchTo = useCallback((id: string, to: Arrive) => {
    pickSystem(id);
    setArrive(to);
    setCurrent(id);
  }, []);
  return { items, current, arrive, reload, switchTo };
}
