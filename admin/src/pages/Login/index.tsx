import React from 'react';
import { Button, Card, Result, Space, Typography } from 'antd';

export default function LoginPage() {
  const from = typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('from') : null;
  return (
    <div
      style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
        background: 'linear-gradient(135deg, var(--ant-color-primary-bg) 0%, var(--ant-color-bg-layout) 100%)',
      }}
    >
      <Card style={{ width: '100%', maxWidth: 640 }}>
        <Result
          status="info"
          title="Heart 管理端 · 网关管控"
          subTitle="使用 BrainID 管理员账号（usertype=admin）登录。"
          extra={
            <Space wrap>
              <Button type="primary" size="large" href="/auth/brainid/login">
                使用 BrainID 管理员账号登录
              </Button>
              <Button size="large" href="/gateway/models">
                返回网关管控
              </Button>
            </Space>
          }
        />
        <Typography.Paragraph type="secondary">
          登录由 Heart 的 BrainID OIDC 流程处理，回调成功后写入 <Typography.Text code>heart_admin_session</Typography.Text>{' '}
          Cookie。本管理端不提供本地密码登录。
        </Typography.Paragraph>
        <Typography.Paragraph type="secondary">
          如需返回刚刚的页面，登录成功后请重新打开该地址。
          {from ? (
            <>
              {' '}目标地址：<Typography.Text code>{from}</Typography.Text>
            </>
          ) : null}
        </Typography.Paragraph>
      </Card>
    </div>
  );
}
