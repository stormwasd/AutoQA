
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Checkbox, Empty, Form, Input, Modal, Select, Spin, Tabs, Tag } from 'antd'
import { ArrowLeft, FlaskConical, Play, Sparkles } from 'lucide-react'
import { useState } from 'react'
import {
  api, artifact, date, type Case, type Draft, type Job, type Plan, type Release, type ReleaseDetail,
  type Report, type Run, type Target,
} from './api'

const names: Record<string, string> = {
  queued: '排队中', running: '运行中', cancelling: '取消中', cancelled: '已取消',
  completed: '已完成', error: '执行异常', passed: '通过', failed: '失败', blocked: '阻塞',
  pending: '待确认', not_run: '未执行', web: 'Web', api: 'API', visual: '原型走查',
  load: '性能', manual: '人工', smoke: '冒烟', functional: '功能验收', regression: '回归',
}
const colors: Record<string, string> = {
  passed: 'success', failed: 'error', blocked: 'warning', pending: 'processing',
  error: 'error', running: 'processing', queued: 'processing',
}
const label = (value: string) => names[value] || value
const active = (state: string) => ['queued', 'running', 'cancelling'].includes(state)
const status = (value: string) => <Tag color={colors[value]}>{label(value)}</Tag>
const blank: Draft = { summary: '', coverage_gaps: [], cases: [] }
const displayError = (error: unknown) => (error as Error).message
const template: Case = {
  id: 'home-smoke', title: '首页可访问', kind: 'web', mode: 'smoke', priority: 'high',
  source: '核心链路', expected: '页面主标题可见',
  steps: [{ action: 'goto', path: '/' }, { action: 'visible', locator: 'h1' }],
}

function CaseEditor({ initial, onSave }: { initial: Draft; onSave: (draft: Draft) => Promise<void> }) {
  const [summary, setSummary] = useState(initial.summary)
  const [gaps, setGaps] = useState(initial.coverage_gaps.join('\n'))
  const [cases, setCases] = useState(initial.cases.map(item => ({ text: JSON.stringify(item, null, 2) })))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  return <Form layout="vertical" onFinish={async () => {
    setBusy(true); setError('')
    try {
      await onSave({ summary, coverage_gaps: gaps.split('\n').map(line => line.trim()).filter(Boolean),
        cases: cases.map((item, index) => {
          try { return JSON.parse(item.text) as Case }
          catch { throw new Error('用例 ' + (index + 1) + ' 的 JSON 格式不正确') }
        }) })
    } catch (error) { setError(displayError(error)) }
    finally { setBusy(false) }
  }}>
    <Form.Item label="计划摘要"><Input.TextArea value={summary} onChange={event => setSummary(event.target.value)} /></Form.Item>
    <Form.Item label="覆盖缺口，每行一条"><Input.TextArea value={gaps} onChange={event => setGaps(event.target.value)} /></Form.Item>
    {cases.map((item, index) => <div className="form-card editor" key={index}>
      <div className="section-line"><strong>用例 {index + 1}</strong>
        <Button danger type="text" onClick={() => setCases(cases.filter((_, position) => position !== index))}>删除</Button></div>
      <Input.TextArea aria-label={'用例代码 ' + (index + 1)} rows={9} value={item.text}
        onChange={event => setCases(cases.map((row, position) => position === index ? { text: event.target.value } : row))} />
    </div>)}
    {error && <Alert type="error" className="prose" message={error} />}
    <div className="actions">
      <Button onClick={() => setCases([...cases, { text: JSON.stringify({
        ...template, id: 'case-' + crypto.randomUUID().slice(0, 8),
      }, null, 2) }])}>添加用例</Button>
      <Button htmlType="submit" type="primary" loading={busy}>保存新草稿</Button>
    </div>
  </Form>
}

function CaseResult({ item, release, report, update, retest }: {
  item: Report['cases'][number]; release: Release; report: Report; update: () => void;
  retest: (id: string) => void;
}) {
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const job = item.job
  const result = job?.result
  const reference = release.references.find(ref => ref.name === item.reference)
  const defect = report.defects.find(row => row.case_id === item.id)
  async function action(path: string, body: unknown) {
    setBusy(true); setError('')
    try { await api(path, body); update() }
    catch (error) { setError(displayError(error)) }
    finally { setBusy(false) }
  }
  return <Card size="small" className="result-card" title={item.title}
    extra={status(result?.outcome || job?.state || 'not_run')}>
    <p>{label(item.mode)} · {label(item.kind)} · {item.source}</p>
    {item.prerequisites && <p>前置条件 · {item.prerequisites}</p>}
    <p>预期 · {item.expected}</p>
    {job?.wait_reason && <p>{job.wait_reason}</p>}
    {result && <>
      <p>{result.detail}</p>
      {result.actual && <p className="prose">实际 · {result.actual}</p>}
      {Object.keys(result.metrics).length > 0 && <dl className="metrics">
        {Object.entries(result.metrics).map(([key, value]) => <div key={key}>
          <dt>{({ requests: '请求数', users: '并发用户', seconds: '时长（秒）', requests_per_second: '请求/秒',
            p95_ms: 'P95（ms）', error_rate_percent: '错误率（%）', different_pixel_percent: '像素差异（%）'
          } as Record<string, string>)[key] || key}</dt><dd>{value}</dd></div>)}
      </dl>}
      {reference && result.artifacts['actual.png'] && <div className="compare">
        {[['原型 · ' + reference.state, reference.artifact_id], ['实际', result.artifacts['actual.png']],
          ['差异', result.artifacts['diff.png']]].filter(([, key]) => key).map(([title, key]) =>
          <figure key={key}><figcaption>{title}</figcaption><a href={artifact(key)} target="_blank" rel="noreferrer">
            <img src={artifact(key)} alt={title} loading="lazy" /></a></figure>)}
      </div>}
      <div className="actions">{Object.entries(result.artifacts).map(([name, id]) =>
        <a key={name} href={artifact(id)} target="_blank" rel="noreferrer">{name}</a>)}</div>
      {result.outcome === 'pending' && !item.pending_reason && ['visual', 'manual'].includes(item.kind) &&
        <div className="verdict">
          <Input aria-label="判定说明" placeholder="填写实际结果或差异确认说明" value={note} onChange={event => setNote(event.target.value)} maxLength={300} />
          <Button loading={busy} disabled={!note.trim()} onClick={() =>
            action('/runs/' + report.id + '/cases/' + item.id + '/verdict', { outcome: 'passed', note })}>确认通过</Button>
          <Button danger loading={busy} disabled={!note.trim()} onClick={() =>
            action('/runs/' + report.id + '/cases/' + item.id + '/verdict', { outcome: 'failed', note })}>确认失败</Button>
        </div>}
      {result.outcome === 'failed' && <div className="actions">
        {!defect && <Button loading={busy} onClick={() => action('/defects', { run_id: report.id, case_id: item.id })}>生成缺陷草稿</Button>}
        <Button onClick={() => retest(item.id)}>选择修复版复测</Button>
      </div>}
      {defect && <details className="form-card"><summary>缺陷草稿 · {defect.title}</summary>
        <p>版本 · {defect.version} / {defect.target}</p>
        <p>预期 · {defect.expected}</p><p className="prose">实际 · {defect.actual}</p>
        {!!defect.steps.length && <pre className="mono">{JSON.stringify(defect.steps, null, 2)}</pre>}
      </details>}
    </>}
    {error && <Alert type="error" message={error} />}
  </Card>
}

function Retest({ report, caseId, close, open }: {
  report: Report; caseId: string | undefined; close: () => void; open: (id: string) => void;
}) {
  const [target, setTarget] = useState<string>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const releases = useQuery({ queryKey: ['releases'], queryFn: () => api<Release[]>('/releases'), enabled: !!caseId })
  return <Modal title="选择修复版复测" open={!!caseId} onCancel={close} destroyOnHidden
    okText="创建复测任务" confirmLoading={busy} okButtonProps={{ disabled: !target }}
    onOk={async () => {
      if (!target) return
      setBusy(true); setError('')
      try {
        const next = await api<Run>('/runs/' + report.id + '/retest',
          { release_id: target, case_id: caseId }, crypto.randomUUID())
        open(next.release_id + '/' + next.id)
      } catch (error) { setError(displayError(error)) }
      finally { setBusy(false) }
    }}>
    <p className="prose">选择同一测试环境的已登记修复版。复测将沿用原用例和前置依赖。</p>
    <Select style={{width: '100%'}} value={target} onChange={setTarget} placeholder="选择修复版"
      options={(releases.data || []).filter(row => row.target === report.release.target && row.id !== report.release.id)
        .map(row => ({ label: row.title + ' · ' + row.version, value: row.id }))} />
    {error && <Alert className="prose" type="error" message={error} />}
  </Modal>
}

function RunView({ runId, open }: { runId: string; open: (id: string) => void }) {
  const cache = useQueryClient()
  const [retest, setRetest] = useState<string>()
  const [error, setError] = useState('')
  const query = useQuery({
    queryKey: ['run', runId], queryFn: () => api<Report>('/runs/' + runId),
    refetchInterval: current => active(current.state.data?.state || '') ? 1500 : false,
  })
  if (query.isPending) return <Spin />
  if (query.isError) return <Alert type="error" message={query.error.message} />
  const report = query.data
  const update = () => void cache.invalidateQueries({ queryKey: ['run', runId] })
  return <section className="surface">
    <div className="section-line"><h2>版本测试报告</h2>
      <div className="actions">{status(report.state)}
        {report.retry_of && <Button onClick={async () => {
          try {
            const prior = await api<Report>('/runs/' + report.retry_of)
            open(prior.release_id + '/' + prior.id)
          } catch (error) { setError(displayError(error)) }
        }}>查看原执行</Button>}
        {active(report.state) && <Button danger disabled={report.state === 'cancelling'} onClick={async () => {
          try { await api('/runs/' + runId + '/cancel', {}); update() }
          catch (error) { setError(displayError(error)) }
        }}>取消执行</Button>}</div>
    </div>
    <div className="actions">{Object.entries(report.counts).map(([key, count]) =>
      <Tag key={key} color={colors[key]}>{label(key)} {count}</Tag>)}</div>
    {!!report.coverage_gaps.length && <Alert showIcon type="warning" className="summary-alert"
      message="覆盖缺口" description={<ul>{report.coverage_gaps.map(gap => <li key={gap}>{gap}</li>)}</ul>} />}
    {error && <Alert type="error" message={error} />}
    {report.cases.map(item => <CaseResult key={item.id} item={item} report={report} release={report.release}
      update={update} retest={setRetest} />)}
    <Retest key={retest} caseId={retest} report={report} open={open} close={() => setRetest(undefined)} />
  </section>
}

export function ReleaseWorkspace({ id, targets, open }: { id: string; targets: Target[]; open: (id: string) => void }) {
  const [releaseId, runId] = id.split('/')
  const cache = useQueryClient()
  const [error, setError] = useState('')
  const [planId, setPlanId] = useState('')
  const [editor, setEditor] = useState<Draft>()
  const [selection, setSelection] = useState<string[]>()
  const [busy, setBusy] = useState(false)
  const refresh = () => cache.invalidateQueries({ queryKey: ['release', releaseId] })
  const data = useQuery({
    queryKey: ['release', releaseId], queryFn: () => api<ReleaseDetail>('/releases/' + releaseId),
    refetchInterval: query => (query.state.data?.planning.some(job => active(job.state)) ||
      query.state.data?.runs.some(run => active(run.state))) ? 1500 : false,
  })
  if (data.isPending) return <Spin />
  if (data.isError) return <Alert type="error" message={data.error.message} />
  const { release, plans, planning, runs } = data.data
  const plan = plans.find(row => row.id === planId) || plans[0]
  const cases = selection || plan?.cases.map(item => item.id) || []
  const target = targets.find(row => row.id === release.target)
  async function action(work: () => Promise<unknown>) {
    setBusy(true); setError('')
    try { await work(); await refresh() }
    catch (error) { setError(displayError(error)) }
    finally { setBusy(false) }
  }
  return <>
    <Button type="link" icon={<ArrowLeft size={15} />} onClick={() => open(runId ? releaseId : '')}>
      {runId ? '返回版本详情' : '返回提测列表'}
    </Button>
    <div className="details-header">
      <h1>{release.title}</h1>
      <div className="actions"><Tag>{release.version}</Tag><span className="dim">{target?.label || release.target}</span>
        <span className="dim">{date(release.created_at)}</span></div>
    </div>
    {runId ? <RunView runId={runId} open={open} /> : <Tabs items={[
      { key: 'plan', label: '测试计划', children: <section className="surface">
        <div className="section-line"><h2>测试计划</h2><div className="actions">
          <Button icon={<Sparkles size={15} />} loading={busy} onClick={() => action(() =>
            api('/releases/' + releaseId + '/generate', {}, crypto.randomUUID()))}>Agent 生成计划</Button>
          <Button onClick={() => setEditor(plan || blank)}>{plan ? '编辑为新草稿' : '新建草稿'}</Button>
        </div></div>
        {planning[0] && <Alert showIcon className="summary-alert" type={planning[0].state === 'error' ? 'error' : 'info'}
          message={'Agent 规划 · ' + label(planning[0].state)}
          description={planning[0].result?.detail || planning[0].wait_reason} />}
        {error && <Alert type="error" message={error} />}
        {!plan ? <Empty description="暂无计划草稿" /> : <>
          <div className="section-line">
            <Select aria-label="计划版本" style={{ minWidth: 210 }} value={plan.id} onChange={value => {
              setPlanId(value); setSelection(undefined)
            }} options={plans.map(row => ({ value: row.id, label: date(row.created_at) + (row.reviewed ? ' · 已确认' : ' · 草稿') }))} />
            <div className="actions">
              {plan.reviewed ? <Button icon={<Play size={15} />} type="primary" disabled={!cases.length}
                loading={busy} onClick={() => action(async () => {
                  const run = await api<Run>('/releases/' + releaseId + '/runs',
                    { plan_id: plan.id, case_ids: cases }, crypto.randomUUID())
                  open(releaseId + '/' + run.id)
                })}>运行所选用例</Button> :
                <Button type="primary" disabled={!plan.cases.length} loading={busy} onClick={() => action(() =>
                  api('/releases/' + releaseId + '/approve', { plan_id: plan.id }))}>确认计划</Button>}
            </div>
          </div>
          <p className="prose">{plan.summary}</p>
          {!!plan.coverage_gaps.length && <Alert showIcon type="warning" className="summary-alert" message="覆盖缺口"
            description={<ul>{plan.coverage_gaps.map(gap => <li key={gap}>{gap}</li>)}</ul>} />}
          {plan.cases.map(item => <div className="row-detail" key={item.id}><div>
            <Checkbox checked={cases.includes(item.id)} disabled={!plan.reviewed} onChange={event =>
              setSelection(event.target.checked ? [...cases, item.id] : cases.filter(key => key !== item.id))}>
              <strong>{item.title}</strong>
            </Checkbox>
            <p className="dim">{label(item.mode)} · {label(item.kind)} · {item.source}</p>
            <p>预期 · {item.expected}</p>
            {item.pending_reason && <p className="dim">待确认 · {item.pending_reason}</p>}
          </div>{item.priority === 'high' && <Tag color="volcano">高风险</Tag>}</div>)}
        </>}
      </section> },
      { key: 'runs', label: '执行记录', children: <section className="surface">
        <h2>执行记录</h2>
        {!runs.length && <Empty description="暂无执行记录" />}
        {runs.map(run => <div className="row-detail" key={run.id}>
          <div><strong>{run.retry_of ? '修复复测' : '版本测试'} · {date(run.created_at)}</strong>
            <p>{status(run.state)}</p></div>
          <Button onClick={() => open(releaseId + '/' + run.id)}>查看结果</Button></div>)}
      </section> },
      { key: 'materials', label: '提测资料', children: <section className="surface">
        <h2>变更说明</h2><p className="prose">{release.changes}</p>
        <h2>验收条件</h2><p className="prose">{release.acceptance || '待补充'}</p>
        <h2>已有用例</h2><p className="prose">{release.existing_cases || '暂无'}</p>
        <h2>附件</h2><div className="actions">
          {release.openapi_artifact_id && <a href={artifact(release.openapi_artifact_id)}>OpenAPI 文档</a>}
          {release.references.map(ref => <a key={ref.name} href={artifact(ref.artifact_id)} target="_blank" rel="noreferrer">{ref.name}</a>)}
        </div>
      </section> },
    ]} />}
    <Modal open={!!editor} onCancel={() => setEditor(undefined)} destroyOnHidden
      title={<span><FlaskConical size={16} /> 编辑测试计划</span>} width={820} footer={null}>
      {editor && <CaseEditor initial={editor} onSave={async draft => {
        const result = await api<Plan>('/releases/' + releaseId + '/plans', draft)
        setPlanId(result.id); setSelection(undefined); setEditor(undefined); await refresh()
      }} />}
    </Modal>
  </>
}
