
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { Alert, App as AntApp, Button, ConfigProvider, Empty, Form, Input, Spin, Tag } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { ArrowDownRight, ArrowUpRight, FlaskConical, Layers3, LogOut, Plus, Settings } from 'lucide-react'
import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { api, date, type Release, type Target } from './api'
import { CreateRelease } from './release-form'
import { SettingsPage } from './settings-page'
import { ReleaseWorkspace } from './workspace'
import './style.css'

const cache = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 1000 } } })
type Account = { username: string; is_admin: boolean }

function Brand() {
  return <div className="brand"><span className="mark"><FlaskConical size={19} /></span><span>AutoQA</span></div>
}

function Login() {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  return <main className="login">
    <div className="login-card">
      <Brand />
      <h1>版本测试工作台</h1>
      <Form layout="vertical" onFinish={async (values) => {
        setBusy(true)
        setError('')
        try { cache.setQueryData(['me'], await api<Account>('/login', values)) }
        catch (error) { setError(String((error as Error).message)) }
        finally { setBusy(false) }
      }}>
        <Form.Item name="username" label="用户名" rules={[{ required: true }]}>
          <Input autoComplete="username" />
        </Form.Item>
        <Form.Item name="password" label="密码" rules={[{ required: true }]}>
          <Input.Password autoComplete="current-password" />
        </Form.Item>
        {error && <Alert type="error" message={error} />}
        <Button type="primary" htmlType="submit" block loading={busy}>登录</Button>
      </Form>
    </div>
  </main>
}

function Overview({ open, targets }: { open: (id: string) => void; targets: Target[] }) {
  const data = useQuery({ queryKey: ['releases'], queryFn: () => api<Release[]>('/releases') })
  const [search, setSearch] = useState('')
  const rows = (data.data || []).filter(item =>
    (item.title + ' ' + item.version).toLowerCase().includes(search.trim().toLowerCase()))
  return <>
    <div className="overview-heading">
      <span><Layers3 size={16} /> 测试工作台</span>
      <h1>版本提测</h1>
      <p>管理 Web 版本的测试计划、执行记录和复测结果。</p>
      <ArrowDownRight className="overview-accent" aria-hidden="true" size={128} strokeWidth={1} />
    </div>
    <section className="surface">
      <div className="section-line"><h2>提测记录</h2>
        <Input.Search aria-label="搜索版本" placeholder="搜索模块或版本" value={search}
          onChange={event => setSearch(event.target.value)} allowClear style={{ maxWidth: 240 }} />
      </div>
      {data.isPending ? <Spin /> : data.isError ? <Alert type="error" message={data.error.message} /> :
        rows.length ? <div className="release-list">{rows.map(item =>
          <button type="button" className="release-row" onClick={() => open(item.id)} key={item.id}>
            <span className="row-icon"><Layers3 size={19} /></span>
            <span className="release-name"><strong>{item.title}</strong><small>{item.changes.split('\n')[0]}</small></span>
            <Tag>{item.version}</Tag>
            <span className="dim">{targets.find(target => target.id === item.target)?.label || item.target}</span>
            <span className="dim">{date(item.created_at)}</span><ArrowUpRight size={16} />
          </button>)}</div> : <Empty description={search ? '没有匹配的版本' : '暂无提测记录'} />}
    </section>
  </>
}

function Dashboard({ account }: { account: Account }) {
  const [selected, setSelected] = useState(() => location.hash.slice(1))
  const [creating, setCreating] = useState(false)
  const { message } = AntApp.useApp()
  const targets = useQuery({ queryKey: ['targets'], queryFn: () => api<Target[]>('/targets') })
  const showSettings = selected === 'settings' && account.is_admin
  function open(id: string) {
    setSelected(id)
    history.replaceState(null, '', id ? '#' + id : location.pathname)
  }
  return <div className="app-shell">
    <aside className="sidebar">
      <Brand />
      <div className="sidebar-nav"><Button block type="text" icon={<Layers3 size={17} />}
        aria-current={showSettings ? undefined : 'page'} onClick={() => open('')}>版本提测</Button>
        {account.is_admin && <Button block type="text" icon={<Settings size={17} />}
          aria-current={showSettings ? 'page' : undefined} onClick={() => open('settings')}>系统设置</Button>}
      </div>
      <div className="account"><span className="avatar">{account.username.charAt(0).toUpperCase()}</span>
        <span>{account.username}</span><Button aria-label="退出登录" type="text" icon={<LogOut size={16} />}
          onClick={async () => {
            try { await api('/logout', {}); cache.clear(); location.hash = ''; cache.setQueryData(['me'], null) }
            catch (error) { message.error((error as Error).message) }
          }} /></div>
    </aside>
    <main className="workspace">
      <header className="topbar"><span>工作台 <span className="dim">/</span> {showSettings ? '系统设置' : '版本提测'}</span>
        {showSettings ? <Button onClick={() => open('')}>返回提测</Button> :
          <div className="actions">
            {account.is_admin && <Button className="mobile-settings" aria-label="系统设置"
              icon={<Settings size={16} />} onClick={() => open('settings')} />}
            <Button type="primary" icon={<Plus size={16} />} onClick={() => setCreating(true)}>新建提测</Button>
          </div>}
      </header>
      <div className="workspace-body">
        {targets.isError && <Alert type="error" message={targets.error.message} />}
        {showSettings ? <SettingsPage /> : selected && selected !== 'settings' ? <ReleaseWorkspace key={selected} id={selected} open={open} targets={targets.data || []} /> :
          <Overview targets={targets.data || []} open={open} />}
      </div>
    </main>
    <CreateRelease open={creating} targets={targets.data || []}
      close={() => setCreating(false)} saved={id => { setCreating(false); open(id) }} />
  </div>
}

function Root() {
  const user = useQuery({ queryKey: ['me'], queryFn: () => api<Account>('/me') })
  return user.isPending ? <div className="loading"><Spin /></div> :
    user.data ? <Dashboard account={user.data} /> : <Login />
}

createRoot(document.getElementById('root')!).render(
  <StrictMode><ConfigProvider locale={zhCN} theme={{
    token: { colorPrimary: '#167463', colorText: '#16262a', colorBorder: '#d8e1de',
      colorBgLayout: '#f4f7f5', borderRadius: 9, fontFamily: 'Inter, system-ui, "Microsoft YaHei", sans-serif' },
  }}><QueryClientProvider client={cache}><AntApp><Root /></AntApp></QueryClientProvider></ConfigProvider></StrictMode>,
)
