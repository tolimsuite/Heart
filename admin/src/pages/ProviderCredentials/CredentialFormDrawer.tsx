import React, { useMemo, useState } from 'react';
import { DrawerForm, ProFormText } from '@ant-design/pro-components';
import { Alert, Typography } from 'antd';
import { upsertProviderCredential, type ProviderCredentialItem } from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import {
  CREDENTIAL_FIELD_LABELS as CL,
  CREDENTIAL_FIELD_TOOLTIPS as CT,
  credentialSourceLabel,
} from '../GatewayModels/labels';

export interface CredentialFormState {
  mode: 'create' | 'edit';
  record?: ProviderCredentialItem;
  nonce: number;
}

interface Props {
  state: CredentialFormState;
  onClose: () => void;
  onSaved: () => void;
}

interface CredentialFormValues {
  env_name: string;
  provider: string;
  secret_reference: string;
}

const ENV_NAME_RE = /^[A-Z][A-Z0-9_]{1,127}$/;
const PROVIDER_RE = /^[a-z0-9][a-z0-9_.:-]{0,63}$/;
const ENV_REFERENCE_RE = /^env:[A-Z][A-Z0-9_]{1,127}$/;
const VAULT_REFERENCE_RE = /^vault:[A-Za-z0-9_./-]+(?:#[A-Za-z0-9_-]+)?$/;

function isValidSecretReference(value: string): boolean {
  if (ENV_REFERENCE_RE.test(value)) return true;
  return VAULT_REFERENCE_RE.test(value) && !value.includes('..');
}

export default function CredentialFormDrawer({ state, onClose, onSaved }: Props) {
  const isEdit = state.mode === 'edit';
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  const initialValues = useMemo<Partial<CredentialFormValues>>(() => {
    if (isEdit && state.record) {
      return { env_name: state.record.env_name, provider: state.record.provider, secret_reference: '' };
    }
    return { env_name: '', provider: '', secret_reference: '' };
  }, [isEdit, state.record]);

  const handleFinish = async (values: CredentialFormValues) => {
    setErrorText(null);
    setSubmitting(true);
    try {
      const envName = isEdit ? state.record?.env_name ?? '' : String(values.env_name || '').trim();
      const saved = await upsertProviderCredential(envName, {
        provider: String(values.provider || '').trim().toLowerCase(),
        secret_reference: String(values.secret_reference || '').trim(),
      });
      feedback.success(`已保存凭证引用 ${saved.env_name}（接入渠道=${saved.provider}，版本=${saved.version}）`);
      onSaved();
      return true;
    } catch (error: unknown) {
      let messageText: string;
      if (isApiRequestError(error)) {
        messageText = `${error.message}${error.code ? `（${error.code}）` : ''}`;
        if (!error.notified) feedback.error(error.message);
      } else {
        messageText = (error as Error)?.message ?? '保存凭证引用失败';
        feedback.error(messageText);
      }
      setErrorText(messageText);
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <DrawerForm<CredentialFormValues>
      title={isEdit ? `编辑凭证引用 · ${state.record?.env_name ?? ''}` : '新增接入渠道凭证'}
      open
      width={720}
      initialValues={initialValues}
      onFinish={handleFinish}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
      drawerProps={{ destroyOnHidden: true, maskClosable: false, keyboard: false }}
      submitter={{
        searchConfig: { submitText: isEdit ? '保存凭证引用' : '新增凭证', resetText: '取消' },
        resetButtonProps: { onClick: () => onClose() },
        submitButtonProps: { loading: submitting },
      }}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="密钥引用不是明文密钥"
        description="允许环境变量引用（env:大写变量名，例如 env:TENCENT_API_KEY）或 Vault 引用（vault:路径[#字段]）。服务端不会返回原引用；编辑时请重新填写引用。"
      />
      {errorText ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message="保存凭证引用失败"
          description={errorText}
        />
      ) : null}
      {isEdit ? (
        <Typography.Paragraph type="secondary">
          当前接入渠道：{state.record?.provider ?? '—'}，凭证来源：{credentialSourceLabel(state.record?.source)}，版本：{state.record?.version ?? '—'}。保存将生成新版本。
        </Typography.Paragraph>
      ) : null}
      <ProFormText
        name="env_name"
        label={CL.env_name}
        tooltip={CT.env_name}
        width="md"
        placeholder="例如 TENCENT_API_KEY_UI"
        fieldProps={{ disabled: isEdit, maxLength: 128 }}
        rules={[
          { required: true, message: '请输入环境变量名（env_name）' },
          { pattern: ENV_NAME_RE, message: '环境变量名（env_name）需大写字母开头，仅允许 A-Z、0-9、下划线，长度 2–128' },
        ]}
      />
      <ProFormText
        name="provider"
        label={CL.provider}
        tooltip={CT.provider}
        width="md"
        placeholder="例如 tencent"
        normalize={(value: any) => (value ? String(value).toLowerCase() : value)}
        fieldProps={{ maxLength: 64 }}
        rules={[
          { required: true, message: '请输入接入渠道（provider）' },
          { pattern: PROVIDER_RE, message: '接入渠道（provider）需小写字母或数字开头，仅允许 a-z、0-9、下划线、点、冒号、连字符，最长 64' },
        ]}
      />
      <ProFormText
        name="secret_reference"
        label={CL.secret_reference}
        tooltip={CT.secret_reference}
        width="lg"
        placeholder="环境变量引用如 env:TENCENT_API_KEY，或 Vault 引用 vault:path[#field]"
        fieldProps={{ maxLength: 512 }}
        rules={[
          { required: true, message: '请输入密钥引用（secret_reference）' },
          {
            validator: async (_, value: any) => {
              const reference = String(value ?? '').trim();
              if (!reference) throw new Error('请输入密钥引用（secret_reference）');
              if (isValidSecretReference(reference)) return;
              throw new Error('密钥引用（secret_reference）必须是环境变量引用 env:UPPER_SNAKE_CASE 或 Vault 引用 vault:path[#field]，不能填写明文密钥');
            },
          },
        ]}
      />
    </DrawerForm>
  );
}
