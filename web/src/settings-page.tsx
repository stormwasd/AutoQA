import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Form, Input, Select, Spin, Switch } from 'antd'
import { Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { api } from './api'

type Environment = {
  id: string; label: string; base_url: string; resource_group: string;
  extra_browser_origins: string[]; secret_names: string[]; performance_enabled: boolean;
}
type Config = {
  revision: number; targets: Record<string, Omit<Environment, 'id'>>;
  model: { base_url: string; name: string }; model_key_configured: boolean;
  secret_names: string[]; can_save_secrets: boolean;
}
type Values = {
  targets: Environment[]; model: Config['model']; model_key?: string; clear_model_key?: boolean;
  secrets?: { name: string; value: string }[]; remove_secrets?: string[];
}
const targetId = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/
const secretId = /^[A-Z][A-Z0-9_]{0,63}$/

function SettingsForm({ config, reload }: { config: Config; reload: () => void }) {
  const [form] = Form.useForm<Values>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [revision, setRevision] = useState(config.revision)
  const cache = useQueryClient()
  const additions = Form.useWatch('secrets', form) || []
  const removals = Form.useWatch('remove_secrets', form) || []
  const names = [...new Set([...config.secret_names, ...additions.map(row => row?.name).filter(name => name && secretId.test(name))])]
    .filter(name => !removals.includes(name)).map(value => ({ value }))
  const update = async (values: Values) => {
    setBusy(true); setError(''); setSaved(false)
    try {
      const targets = values.targets || []
      const ids = targets.map(row => row.id.trim())
      const newSecrets = values.secrets || []
      if (ids.length !== new Set(ids).size) throw new Error('测试环境标识不能重复')
      if (newSecrets.length !== new Set(newSecrets.map(row => row.name)).size) throw new Error('凭据名称不能重复')
      const next = await api<Config>('/settings', {
        revision, model: values.model,
        targets: Object.fromEntries(targets.map(({ id, ...target }) => [id.trim(), target])),
        model_key: values.model_key || undefined, clear_model_key: values.clear_model_key || false,
        secrets: Object.fromEntries(newSecrets.map(({ name, value }) => [name, value])),
        remove_secrets: values.remove_secrets || [],
      })
      setSaved(true)
      setRevision(next.revision)
      cache.setQueryData(['settings'], next)
      form.setFieldsValue({ model_key: '', clear_model_key: false, secrets: [], remove_secrets: [] })
      await cache.invalidateQueries({ queryKey: ['targets'] })
    } catch (error) { setError((error as Error).message) }
    finally { setBusy(false) }
  }
  return <Form form={form} layout="vertical" onFinish={update} disabled={busy}
    initialValues={{ model: config.model, targets: Object.entries(config.targets).map(([id, target]) => ({ id, ...target })) }}>
    <section className="surface">
      <div className="section-line"><h2>Agent 模型</h2></div>
      <div className="two-fields">
        <Form.Item name={['model', 'base_url']} label="OpenAI 兼容接口地址">
          <Input placeholder="https://model.example.com/v1" />
        </Form.Item>
        <Form.Item name={['model', 'name']} label="模型名称"><Input /></Form.Item>
      </div>
      <Form.Item name="model_key" label="API Key">
        <Input.Password autoComplete="new-password" disabled={!config.can_save_secrets || busy}
          placeholder={config.model_key_configured ? '已配置，留空保留' : '输入新的 API Key'} />
      </Form.Item>
      {config.model_key_configured && <Form.Item name="clear_model_key" label="清除已配置的 API Key" valuePropName="checked">
        <Switch />
      </Form.Item>}
      <p className="dim">生成计划时，提测资料会发送到此接口。更换接口地址时，请填写新密钥或清除旧密钥。</p>
    </section>
    <section className="surface">
      <div className="section-line"><h2>测试环境</h2></div>
      <Form.List name="targets">
        {(fields, { add, remove }) => <>
          {fields.map(field => <Card className="form-card" size="small" key={field.key}
            title={'环境 ' + (field.name + 1)}
            extra={<Button type="text" danger icon={<Trash2 size={15} />} onClick={() => remove(field.name)}>移除</Button>}>
            <div className="two-fields">
              <Form.Item name={[field.name, 'id']} label="环境标识"
                rules={[{ required: true, pattern: targetId }]}>
                <Input placeholder="qa" readOnly={field.name < Object.keys(config.targets).length &&
                  Object.hasOwn(config.targets, form.getFieldValue(['targets', field.name, 'id']) || '')} />
              </Form.Item>
              <Form.Item name={[field.name, 'label']} label="显示名称" rules={[{ required: true }]}><Input /></Form.Item>
              <Form.Item name={[field.name, 'base_url']} label="站点源地址" rules={[{ required: true }]}>
                <Input placeholder="https://qa.example.com" />
              </Form.Item>
              <Form.Item name={[field.name, 'resource_group']} label="共享资源组" rules={[{ required: true }]}
                tooltip="共用测试账号或后端资源的环境使用同一个组，让相关测试排队执行">
                <Input placeholder="qa" />
              </Form.Item>
            </div>
            <Form.Item name={[field.name, 'extra_browser_origins']} label="浏览器附加源地址">
              <Select mode="tags" placeholder="可填写登录、静态资源等依赖地址" tokenSeparators={[',', ' ']} />
            </Form.Item>
            <div className="two-fields">
              <Form.Item name={[field.name, 'secret_names']} label="可用测试凭据">
                <Select mode="multiple" options={names} />
              </Form.Item>
              <Form.Item name={[field.name, 'performance_enabled']} label="启用基础性能测试" valuePropName="checked">
                <Switch />
              </Form.Item>
            </div>
          </Card>)}
          <Button icon={<Plus size={15} />} onClick={() => add({
            extra_browser_origins: [], secret_names: [], performance_enabled: false,
          })}>添加测试环境</Button>
        </>}
      </Form.List>
    </section>
    <section className="surface">
      <div className="section-line"><h2>测试凭据</h2></div>
      {!config.can_save_secrets && <Alert showIcon type="warning" className="summary-alert"
        message="部署管理员需先启用凭据加密，才能在此保存新密钥和测试凭据。" />}
      <Form.Item name="remove_secrets" label="移除已有凭据" tooltip="移除前请从相关测试环境中取消绑定">
        <Select mode="multiple" options={config.secret_names.map(value => ({ value }))} placeholder="选择要移除的凭据" />
      </Form.Item>
      <Form.List name="secrets">
        {(fields, { add, remove }) => <>
          {fields.map(field => <div className="two-fields" key={field.key}>
            <Form.Item name={[field.name, 'name']} label="凭据名称"
              rules={[{ required: true, pattern: secretId }]}><Input placeholder="QA_PASSWORD" /></Form.Item>
            <Form.Item label="凭据值">
              <div className="actions">
                <Form.Item name={[field.name, 'value']} noStyle rules={[{ required: true }]}>
                  <Input.Password style={{ flex: 1 }} autoComplete="new-password" maxLength={4096} />
                </Form.Item>
                <Button danger type="text" aria-label="取消此次凭据更新" icon={<Trash2 size={15} />}
                  onClick={() => remove(field.name)} />
              </div>
            </Form.Item>
          </div>)}
          <Button icon={<Plus size={15} />} disabled={!config.can_save_secrets} onClick={() => add({})}>新增或更新凭据</Button>
        </>}
      </Form.List>
    </section>
    {error && <Alert type="error" className="summary-alert" message={error} />}
    {saved && <Alert type="success" className="summary-alert" message="设置已保存" />}
    <div className="actions"><Button type="primary" htmlType="submit" loading={busy}>保存设置</Button>
      <Button onClick={reload}>重新载入</Button></div>
  </Form>
}

export function SettingsPage() {
  const query = useQuery({ queryKey: ['settings'], queryFn: () => api<Config>('/settings') })
  const [reload, setReload] = useState(0)
  return <>
    <div className="details-header"><h1>系统设置</h1></div>
    {query.isPending ? <Spin /> : query.isError ? <Alert type="error" message={query.error.message} /> :
      <SettingsForm config={query.data} key={reload} reload={() => void query.refetch().then(result => {
        if (result.isSuccess) setReload(value => value + 1)
      })} />}
  </>
}
