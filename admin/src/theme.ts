import type { ThemeConfig } from 'antd';
import { theme as antdTheme } from 'antd';

/** antd cssVar 作用域 key：开启后 antd 组件根节点会带上该 class。 */
export const HEART_CSS_VAR_KEY = 'heart';

/**
 * Heart admin 的唯一主题入口。
 * 不覆盖 colorPrimary / colorBgLayout / colorBgContainer / colorText /
 * colorBorderSecondary / borderRadius 等：全部走 antd 默认 seed 与派生 token。
 * 仅 Layout 组件 token 引用 colorBgContainer，保持浅色页头/侧栏与白卡片层级。
 */
export const theme: ThemeConfig = {
  cssVar: { key: HEART_CSS_VAR_KEY },
  components: {
    Layout: {
      headerBg: 'var(--ant-color-bg-container)',
      siderBg: 'var(--ant-color-bg-container)',
    },
  },
};

/** 外观预设只引用 antd 别名 token（由 antd 算法生成），页面与预设均不写死 hex。 */
export type BackgroundPresetToken =
  | 'colorPrimaryBg'
  | 'colorSuccessBg'
  | 'colorWarningBg'
  | 'colorErrorBg';

export interface BackgroundPreset {
  key: string;
  label: string;
  /** 缺省 = 不覆盖，使用 antd 默认的 colorBgLayout token。 */
  token?: BackgroundPresetToken;
}

export const APPEARANCE_PRESETS: readonly BackgroundPreset[] = [
  { key: 'default', label: '默认' },
  { key: 'blue', label: '浅蓝', token: 'colorPrimaryBg' },
  { key: 'green', label: '浅绿', token: 'colorSuccessBg' },
  { key: 'gold', label: '浅金', token: 'colorWarningBg' },
  { key: 'red', label: '浅红', token: 'colorErrorBg' },
];

export type BackgroundPreference =
  | { mode: 'default' }
  | { mode: 'preset'; preset: string }
  | { mode: 'custom'; color: string };

export const DEFAULT_BACKGROUND_PREFERENCE: BackgroundPreference = { mode: 'default' };

export function isAppearancePreset(key: unknown): key is string {
  return typeof key === 'string' && APPEARANCE_PRESETS.some((preset) => preset.key === key);
}

const BASE_DESIGN_TOKEN = antdTheme.getDesignToken(theme);

/** 取 antd 算法生成的预设背景 token；无预设 token 时返回 undefined（不覆盖 colorBgLayout）。 */
export function resolvePresetBackground(presetKey: string): string | undefined {
  const preset = APPEARANCE_PRESETS.find((item) => item.key === presetKey);
  if (!preset?.token) return undefined;
  return BASE_DESIGN_TOKEN[preset.token];
}

/**
 * 预设按钮固定展示色：始终取 antd 基础主题算法生成的 token，
 * 不随当前自定义背景（token.colorBgLayout 覆盖）漂移。
 */
export function resolvePresetSwatch(presetKey: string): string | undefined {
  const preset = APPEARANCE_PRESETS.find((item) => item.key === presetKey);
  if (!preset) return undefined;
  return preset.token ? BASE_DESIGN_TOKEN[preset.token] : BASE_DESIGN_TOKEN.colorBgLayout;
}

/** 把本地外观偏好合成 ConfigProvider ThemeConfig：只覆盖 token.colorBgLayout。 */
export function createHeartTheme(preference: BackgroundPreference): ThemeConfig {
  let colorBgLayout: string | undefined;
  if (preference.mode === 'preset') colorBgLayout = resolvePresetBackground(preference.preset);
  else if (preference.mode === 'custom') colorBgLayout = preference.color;
  if (!colorBgLayout) return theme;
  return {
    ...theme,
    token: { ...(theme.token ?? {}), colorBgLayout },
  };
}

/**
 * ProLayout 的 token 同样引用 antd CSS 变量：主题切换 colorBgLayout 后底层背景自动跟随；
 * header / sider 使用 colorBgContainer，保持浅色 ProLayout 与白卡片。
 * 不改布局结构、间距或字号层级。
 */
export const HEART_PRO_LAYOUT_TOKEN = {
  bgLayout: 'var(--ant-color-bg-layout)',
  header: {
    colorBgHeader: 'var(--ant-color-bg-container)',
    colorBgScrollHeader: 'var(--ant-color-bg-container)',
  },
  sider: {
    colorMenuBackground: 'var(--ant-color-bg-container)',
  },
  pageContainer: {
    colorBgPageContainer: 'transparent',
  },
};
