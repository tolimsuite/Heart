import React, { createContext, useCallback, useContext, useMemo, useState } from 'react';
import type { ThemeConfig } from 'antd';
import {
  createHeartTheme,
  DEFAULT_BACKGROUND_PREFERENCE,
  isAppearancePreset,
  type BackgroundPreference,
} from '../theme';

/** 外观偏好只保存在当前浏览器；不改数据库、不调用后端。 */
export const APPEARANCE_STORAGE_KEY = 'heart-admin-appearance';

/** 外观抽屉的可见文案集中维护。 */
export const APPEARANCE_COPY = {
  trigger: '外观',
  drawerTitle: '外观设置',
  intro: '仅修改当前浏览器的页面底层背景色；卡片与表格保持白底。不会写入数据库，也不会影响其他用户。',
  currentLabel: '当前背景色',
  presetsTitle: '预设颜色',
  presetsGroup: '页面背景颜色预设',
  customTitle: '自定义颜色',
  customHintTitle: '自由取色',
  customHint: '支持任意浅色 HEX，选择后即时生效',
  customTag: '自定义',
  lightHint: '建议选择浅色背景，以保证表格与文字清晰可读。',
  reset: '恢复默认',
  done: '完成',
} as const;

const HEX_COLOR_RE = /^#[0-9a-f]{6}$/i;

/** 统一保存 #RRGGBB（大写）；非法值返回 null，不写入偏好。 */
export function normalizeHexColor(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  let text = value.trim();
  if (/^#[0-9a-f]{3}$/i.test(text)) {
    text = '#' + text.slice(1).split('').map((part) => part + part).join('');
  } else if (/^#[0-9a-f]{8}$/i.test(text)) {
    if (text.slice(7).toLowerCase() !== 'ff') return null;
    text = text.slice(0, 7);
  }
  if (!HEX_COLOR_RE.test(text)) return null;
  return text.toUpperCase();
}

function readStoredPreference(): BackgroundPreference {
  if (typeof window === 'undefined') return DEFAULT_BACKGROUND_PREFERENCE;
  try {
    const raw = window.localStorage.getItem(APPEARANCE_STORAGE_KEY);
    if (!raw) return DEFAULT_BACKGROUND_PREFERENCE;
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      // 兼容旧版直接存纯 HEX 的值。
      parsed = raw;
    }
    if (typeof parsed === 'string') {
      const legacy = normalizeHexColor(parsed);
      return legacy ? { mode: 'custom', color: legacy } : DEFAULT_BACKGROUND_PREFERENCE;
    }
    if (parsed && typeof parsed === 'object') {
      const value = parsed as {
        mode?: unknown;
        preset?: unknown;
        color?: unknown;
        backgroundColor?: unknown;
      };
      if (value.mode === 'preset' && isAppearancePreset(value.preset)) {
        return value.preset === 'default'
          ? DEFAULT_BACKGROUND_PREFERENCE
          : { mode: 'preset', preset: value.preset };
      }
      if (value.mode === 'custom') {
        const color = normalizeHexColor(value.color);
        if (color) return { mode: 'custom', color };
      }
      // 旧版 { backgroundColor: '#RRGGBB' }：迁移为自定义颜色，不丢用户已有偏好。
      const legacy = normalizeHexColor(value.backgroundColor);
      if (legacy) return { mode: 'custom', color: legacy };
    }
  } catch {
    // 存储不可用或损坏：回落默认主题，不阻断页面。
  }
  return DEFAULT_BACKGROUND_PREFERENCE;
}

function persistPreference(preference: BackgroundPreference): void {
  try {
    if (preference.mode === 'default') {
      window.localStorage.removeItem(APPEARANCE_STORAGE_KEY);
    } else {
      window.localStorage.setItem(APPEARANCE_STORAGE_KEY, JSON.stringify(preference));
    }
  } catch {
    // localStorage 不可用时仍允许本次会话即时生效，不阻断页面。
  }
}

interface AppearanceContextValue {
  preference: BackgroundPreference;
  /** 由外观偏好合成的 antd ThemeConfig；只有 token.colorBgLayout 会变化。 */
  themeConfig: ThemeConfig;
  setPreset: (key: string) => boolean;
  setCustomColor: (value: string) => boolean;
  reset: () => void;
}

const AppearanceContext = createContext<AppearanceContextValue | null>(null);

export function AppearanceProvider({ children }: { children: React.ReactNode }) {
  const [preference, setPreference] = useState<BackgroundPreference>(() => readStoredPreference());

  const setPreset = useCallback((key: string): boolean => {
    if (!isAppearancePreset(key)) return false;
    const next: BackgroundPreference =
      key === 'default' ? DEFAULT_BACKGROUND_PREFERENCE : { mode: 'preset', preset: key };
    setPreference(next);
    persistPreference(next);
    return true;
  }, []);

  const setCustomColor = useCallback((value: string): boolean => {
    const color = normalizeHexColor(value);
    if (!color) return false;
    const next: BackgroundPreference = { mode: 'custom', color };
    setPreference(next);
    persistPreference(next);
    return true;
  }, []);

  const reset = useCallback(() => {
    setPreference(DEFAULT_BACKGROUND_PREFERENCE);
    persistPreference(DEFAULT_BACKGROUND_PREFERENCE);
  }, []);

  const themeConfig = useMemo(() => createHeartTheme(preference), [preference]);

  const value = useMemo<AppearanceContextValue>(
    () => ({ preference, themeConfig, setPreset, setCustomColor, reset }),
    [preference, themeConfig, setPreset, setCustomColor, reset],
  );

  return <AppearanceContext.Provider value={value}>{children}</AppearanceContext.Provider>;
}

export function useAppearance(): AppearanceContextValue {
  const context = useContext(AppearanceContext);
  if (!context) throw new Error('AppearanceProvider is missing');
  return context;
}
