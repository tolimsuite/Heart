import React, { useEffect } from 'react';
import { App as AntdApp, ConfigProvider } from 'antd';
import type { RequestConfig, RunTimeLayoutConfig } from '@umijs/max';
import { setFeedbackApi } from './utils/feedback';
import { AppearanceProvider, useAppearance } from './theme/appearance';
import { HEART_PRO_LAYOUT_TOKEN } from './theme';

export const request: RequestConfig = {
  timeout: 60_000,
};

// Umi layout 插件默认注入 navTheme="dark"；运行时覆盖为浅色。
// token 引用 antd CSS 变量：colorBgLayout 随本地外观偏好变化，header/sider 用 colorBgContainer。
export const layout: RunTimeLayoutConfig = () => ({
  navTheme: 'light',
  token: HEART_PRO_LAYOUT_TOKEN,
});

function FeedbackBridge() {
  const { message } = AntdApp.useApp();
  useEffect(() => {
    setFeedbackApi(message);
  }, [message]);
  return null;
}

/** 读取 AppearanceProvider 的本地偏好，把 ConfigProvider 的 token.colorBgLayout 换成所选背景。 */
function HeartThemeRoot({ children }: { children: React.ReactNode }) {
  const { themeConfig } = useAppearance();
  return <ConfigProvider theme={themeConfig}>{children}</ConfigProvider>;
}

export function rootContainer(container: React.ReactNode) {
  return (
    <AppearanceProvider>
      <HeartThemeRoot>
        <AntdApp>
          <FeedbackBridge />
          {container}
        </AntdApp>
      </HeartThemeRoot>
    </AppearanceProvider>
  );
}
