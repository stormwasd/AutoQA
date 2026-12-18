
import { useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Drawer, Form, Input, InputNumber, Select } from 'antd'
import { Plus, X } from 'lucide-react'
import { useState } from 'react'
import { api, type Reference, type Release, type Target } from './api'

async function upload(kind: string, file: File) {
  const form = new FormData()
  form.set('file', file)
  return api<{id: string}>('/uploads/' + kind, form)
}

type FormValues = Omit<Release, 'references' | 'created_at' | 'id'> & {
  references?: Omit<Reference, 'artifact_id'>[]
}

export function CreateRelease({ open, targets, close, saved }: {
  open: boolean; targets: Target[]; close: () => void; saved: (id: string) => void;
}) {
  const [form] = Form.useForm<FormValues>()
  const [files, setFiles] = useState<Record<number, File>>({})
  const [spec, setSpec] = useState<File>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const cache = useQueryClient()
  return <Drawer open={open} onClose={busy ? undefined : close} title="新建版本提测" width={620} destroyOnClose>
    {!targets.length && <Alert showIcon type="warning" message="暂无已配置的测试环境" />}
    <Form form={form} layout="vertical" onFinish={async (values) => {
      setBusy(true)
      setError('')
      try {
        const references = await Promise.all((values.references || []).map(async (ref, index) => {
          const file = files[index]
          if (!file) throw new Error('请为每个原型条目选择图片')
          return { ...ref, artifact_id: (await upload('prototype', file)).id }
        }))
        const attachment = spec ? (await upload('openapi', spec)).id : undefined
        const result = await api<Release>('/releases', {
          ...values, references, openapi_artifact_id: attachment,
        })
        await cache.invalidateQueries({ queryKey: ['releases'] })
        form.resetFields()
        setSpec(undefined)
        setFiles({})
        saved(result.id)
      } catch (error) { setError((error as Error).message) }
      finally { setBusy(false) }
    }}>
      <Form.Item name="title" label="项目或模块" rules={[{ required: true }]}><Input maxLength={300} /></Form.Item>
      <div className="two-fields">
        <Form.Item name="version" label="版本号 / 构建号" rules={[{ required: true }]}><Input maxLength={300} /></Form.Item>
        <Form.Item name="target" label="测试环境" rules={[{ required: true }]}>
          <Select options={targets.map(item => ({ label: item.label, value: item.id }))} />
        </Form.Item>
      </div>
      <Form.Item name="changes" label="变更说明" rules={[{ required: true }]}>
        <Input.TextArea rows={3} maxLength={20000} placeholder="描述本次修改的功能、页面或接口" />
      </Form.Item>
      <Form.Item name="acceptance" label="验收条件">
        <Input.TextArea rows={3} maxLength={20000} placeholder="填写业务规则、预期和适用的性能目标" />
      </Form.Item>
      <Form.Item name="existing_cases" label="已有用例"><Input.TextArea rows={2} maxLength={20000} /></Form.Item>
      <Form.Item label="接口文档（OpenAPI JSON）">
        <input aria-label="接口文档" type="file" accept="application/json,.json"
          onChange={event => setSpec(event.target.files?.[0])} />
      </Form.Item>
      <Form.List name="references">
        {(fields, { add, remove }) => <>
          {fields.map(field => <div className="form-card" key={field.key}>
            <div className="section-line"><strong>原型 {field.name + 1}</strong>
              <Button aria-label="移除原型" type="text" icon={<X size={16} />} onClick={() => {
                const next = Object.fromEntries(Object.entries(files).filter(([key]) => +key !== field.name)
                  .map(([key, value]) => [+key > field.name ? +key - 1 : +key, value]))
                setFiles(next); remove(field.name)
              }} /></div>
            <Form.Item name={[field.name, 'name']} label="原型名称" rules={[{ required: true }]}><Input /></Form.Item>
            <Form.Item name={[field.name, 'path']} label="页面路径" rules={[{ required: true }]}>
              <Input placeholder="/orders" /></Form.Item>
            <Form.Item name={[field.name, 'state']} label="页面状态" rules={[{ required: true }]}><Input /></Form.Item>
            <div className="two-fields">
              <Form.Item name={[field.name, 'width']} label="宽度"><InputNumber min={320} max={2400} precision={0} /></Form.Item>
              <Form.Item name={[field.name, 'height']} label="高度"><InputNumber min={240} max={1800} precision={0} /></Form.Item>
            </div>
            <input aria-label="原型图片" type="file" accept="image/png,image/jpeg"
              onChange={event => { const file = event.target.files?.[0]; if (file) setFiles({ ...files, [field.name]: file }) }} />
          </div>)}
          <Button icon={<Plus size={15} />} onClick={() => add({ width: 1280, height: 720 })}>添加原型</Button>
        </>}
      </Form.List>
      {error && <Alert style={{ marginTop: 16 }} type="error" message={error} />}
      <div className="form-footer"><Button onClick={close} disabled={busy}>返回</Button>
        <Button loading={busy} type="primary" htmlType="submit">创建提测</Button></div>
    </Form>
  </Drawer>
}
