import React from 'react';
import { Button, Space } from 'antd';
import { LoginOutlined } from '@ant-design/icons';
import AppearanceControl from './AppearanceControl';
import { logoutHeartSession } from '../services/modelRegistry';
import { feedback } from '../utils/feedback';
import { isApiRequestError } from '../services/http';

// ProLayout 全局 header 右侧动作：外观偏好与退出登录，对所有 layout 页面生效。
export default function GlobalHeaderActions() {
  const handleLogout = async () => {
    try {
      const response = await logoutHeartSession();
      feedback.success('已退出 BrainID 管理员会话');
      const logoutUrl = typeof response?.logout_url === 'string' ? response.logout_url.trim() : '';
      window.location.assign(logoutUrl || '/login');
    } catch (error: unknown) {
      if (!isApiRequestError(error) || !error.notified) {
        feedback.error((error as Error)?.message ?? '退出登录失败');
      }
      window.location.assign('/login');
    }
  };

  return (
    <Space size={8}>
      <AppearanceControl />
      <Button size="small" icon={<LoginOutlined />} onClick={() => void handleLogout()}>
        退出登录
      </Button>
    </Space>
  );
}
