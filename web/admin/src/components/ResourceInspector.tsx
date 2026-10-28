import React, { useEffect, useRef, useState } from 'react';
import { useApp } from '../context/AppContext';
import { ResourceKind, ResourcePage } from '../types/resource';
import { Button } from './Button';

const bytes = (n: number | null | undefined) => n == null ? '未获取' : n >= 1073741824 ? `${(n / 1073741824).toFixed(2)} GiB` : `${(n / 1048576).toFixed(1)} MiB`;
export const ResourceInspector: React.FC = () => {
  const { transport, mode } = useApp();
  const [kind, setKind] = useState<ResourceKind>('memory');
  const [umo, setUmo] = useState('');
  const [query, setQuery] = useState('');
  const [offset, setOffset] = useState(0);
  const [revision, refresh] = useState(0);
  const [page, setPage] = useState<ResourcePage | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const sequence = useRef(0);
  useEffect(() => {
    const id = ++sequence.current;
    setBusy(true); setError(''); setPage(null);
    const timer = setTimeout(() => {
      transport.getResources(kind, umo, query.trim(), offset)
        .then(value => { if (id === sequence.current) setPage(value); })
        .catch(err => { if (id === sequence.current) setError(err.message || '资源读取失败'); })
        .finally(() => { if (id === sequence.current) setBusy(false); });
    }, 250);
    return () => { clearTimeout(timer); sequence.current++; };
  }, [transport, kind, umo, query, offset, revision]);
  return <section className="rounded-lg border border-console-700 bg-console-900 p-4 space-y-3" data-testid="resource-inspector">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div><h3 className="font-medium text-console-100">对话记忆与文件</h3><p className="text-xs text-console-400">查看真实历史索引、文件留存和聊天异常；这里只读，不会重放任务。</p></div>
      <Button size="sm" disabled={busy} onClick={() => refresh(n => n + 1)}>刷新资源</Button>
    </div>
    <div className="flex flex-wrap gap-2" role="tablist" aria-label="资源类型">
      {([['memory','对话记忆'],['attachments','附件管理'],['failures','聊天与任务异常']] as const).map(([id,label]) =>
        <Button role="tab" aria-selected={kind === id} key={id} variant={kind === id ? 'primary' : 'outline'} size="sm" onClick={() => { setKind(id); setOffset(0); }}>{label}</Button>)}
    </div>
    <div className="flex flex-wrap gap-2">
      <select aria-label="资源所属窗口" className="max-w-full bg-console-950 text-console-100 border border-console-700 rounded p-2 text-sm" value={umo} onChange={e => { setUmo(e.target.value); setOffset(0); }}>
        <option value="">全部窗口</option>
        {umo && !page?.scopes.some(s => s.id === umo) && <option value={umo}>{umo}</option>}
        {page?.scopes.map(s => <option key={s.id} value={s.id}>{s.title}</option>)}
      </select>
      <input aria-label="搜索资源" placeholder="搜索记忆、文件名或错误原因" value={query} onChange={e => { setQuery(e.target.value); setOffset(0); }} className="min-w-0 flex-1 bg-console-950 text-console-100 border border-console-700 rounded p-2 text-sm" />
    </div>
    {page && <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-console-400">
      <span>可检索记忆 {page.summary.memories} 条</span><span>历史摘录 {page.summary.blocks} 块</span>
      <span>附件 {page.summary.files} 份 / 已知容量 {bytes(page.summary.totalBytes)}</span><span>聊天受阻 {page.summary.chatFailures} 条</span>
      <span>服务器可用 {bytes(page.summary.diskFreeBytes)}</span><span>单文件 {bytes(page.summary.maxFileBytes)}</span>
    </div>}
    {page?.summary.diskFreeBytes != null && page.summary.diskFreeBytes < page.summary.minFreeBytes + 2 * page.summary.maxFileBytes && <p role="alert" className="text-sm text-amber-500">可用空间不足，新增附件转存将受阻；已有原件不会自动删除。</p>}
    {busy ? <p role="status" className="text-sm text-console-400">正在读取资源…</p> : error ? <p role="alert" className="text-sm text-rose-500">{error}</p> : <>
      {!page?.items.length && <p className="text-sm text-console-400">{mode === 'demo' ? '演示模式未接入真实记忆和附件。' : '当前筛选下没有记录。'}</p>}
      <div className="space-y-2 max-h-[32rem] overflow-y-auto">
        {page?.items.map(item => <article key={item.id} className="rounded border border-console-800 p-3 space-y-1">
          <div className="flex flex-wrap justify-between gap-2 text-sm"><strong className="break-all text-console-100">{item.title}</strong><span className="text-console-400">{item.status}{item.size != null ? ` · ${bytes(item.size)}` : ''}</span></div>
          <p className="text-xs text-console-500 break-all">{page.scopes.find(s => s.id === item.umo)?.title || item.umo} · {new Date(item.time).toLocaleString()}</p>
          <p className="text-sm text-console-300 whitespace-pre-wrap break-words">{item.content}</p>
          {item.truncated && <p className="text-xs text-console-500">这里只展示前 3000 字，原文仍保留，可通过机器人的记忆回读工具读取。</p>}
          {item.downloadPath && <a className="inline-block text-sm text-accent underline" href={item.downloadPath.startsWith('/admin/api/v1/attachments/') ? item.downloadPath : undefined} download>下载原文件</a>}
        </article>)}
      </div>
      <div className="flex items-center justify-between gap-2 text-xs text-console-400"><span>共 {page?.total || 0} 条 · 第 {Math.floor(offset / 50) + 1} 页</span>
        <div className="flex gap-2"><Button size="sm" disabled={offset === 0} onClick={() => setOffset(n => Math.max(0,n-50))}>上一页</Button><Button size="sm" disabled={!page?.hasMore} onClick={() => setOffset(n => n+50)}>下一页</Button></div>
      </div>
    </>}
  </section>;
};
