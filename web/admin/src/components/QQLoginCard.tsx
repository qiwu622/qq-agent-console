import React, { useCallback, useEffect, useState } from 'react';
import { useApp } from '../context/AppContext';
import { QQLoginState } from '../types/system';
import { Badge } from './Badge';
import { Button } from './Button';

export const QQLoginCard: React.FC = () => {
  const { transport, bootstrap } = useApp();
  const [state, setState] = useState<QQLoginState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [imageError, setImageError] = useState(false);
  const load = useCallback(async (refresh = false) => {
    setBusy(true); setError(''); setImageError(false);
    try { setState(await (refresh ? transport.refreshQQLogin() : transport.getQQLogin())); }
    catch (err: any) { setError(err.message || '无法检查 QQ 登录状态'); }
    finally { setBusy(false); }
  }, [transport]);
  useEffect(() => { void load(); }, [load]);
  const online = !!state?.isLogin && state?.isOffline === false && state?.accountMatches === true;
  const qrUrl = state?.qrImageUrl === '/admin/api/v1/qq/login/qr' ? state.qrImageUrl : null;
  return <section className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3" data-testid="qq-login-card">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold text-console-100">QQ 登录</h3>
        <Badge variant={error ? 'warning' : online ? 'success' : state?.configured && state?.isLogin === false ? 'danger' : 'neutral'}>
          {error ? '检查失败' : state?.configured === false ? '未配置' : online ? '已登录' : state?.isLogin === false ? '需要登录' : '状态待核对'}
        </Badge>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" loading={busy} onClick={() => load()}>检查登录状态</Button>
        {state?.configured && state.isLogin === false && state.isOffline === false && bootstrap?.role === 'admin' &&
          <Button size="sm" disabled={busy} onClick={() => load(true)}>刷新登录二维码</Button>}
      </div>
    </div>
    <p className="text-xs text-console-400">机器人账号：{state?.expectedAccount || '尚未读取'} · 检测时间：{state?.observedAt ? new Date(state.observedAt).toLocaleString('zh-CN') : '尚无记录'}</p>
    {error && <p role="alert" className="text-xs text-rose-300 break-words">{error}</p>}
    {state?.loginError && <p className="text-xs text-amber-300 break-words">{state.loginError}</p>}
    {state?.configured && state.isLogin === true && state.accountMatches === false && <p className="text-xs text-rose-300">当前登录账号与配置账号不一致，请核对。</p>}
    {state?.configured && state.isOffline === true && <p className="text-xs text-amber-300">已有离线登录会话，请先检查 QQ 连接；不会重新登录或切换账号。</p>}
    {state && !state.configured && <p className="text-xs text-console-400">服务器尚未配置登录检测入口。</p>}
    {!online && qrUrl && !error && <div className="flex flex-col sm:flex-row gap-4 items-start">
      {!imageError ? <img className="w-48 h-48 max-w-full rounded border border-console-700 bg-white p-2 object-contain" src={`${qrUrl}?observedAt=${encodeURIComponent(state?.observedAt || '')}`} alt="机器人 QQ 登录二维码" onError={() => setImageError(true)} />
        : <p className="text-xs text-amber-300">二维码已失效或暂时无法读取，请刷新后重试。</p>}
      <p className="text-xs text-console-400 leading-relaxed">使用机器人账号的手机 QQ 扫码并确认。完成后点击“检查登录状态”，QQ 连接是否恢复以组件检测结果为准。</p>
    </div>}
  </section>;
};
