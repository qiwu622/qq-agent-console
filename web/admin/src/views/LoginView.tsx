import React, { useState } from 'react';
import { ShieldCheck, Loader2, Moon, Sun } from 'lucide-react';
import { useApp } from '../context/AppContext';
import { useTheme } from '../context/ThemeContext';
import { HttpTransport } from '../api/transport';

export const LoginView: React.FC = () => {
  const { transport, refreshBootstrap, bootstrapError, bootstrapLoading, setMode } = useApp();
  const { theme, toggleTheme } = useTheme();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true); setError('');
    try {
      if (!(transport instanceof HttpTransport)) return;
      await transport.login(username, password, code);
      setPassword(''); setCode('');
      await refreshBootstrap();
    } catch (e: any) {
      setError(e.message || '登录失败，请稍后重试');
    } finally { setBusy(false); }
  };
  const input = 'mt-2 w-full rounded-lg border border-console-700 bg-console-950 px-3 py-2.5 text-console-100 focus:outline-none focus:ring-2 focus:ring-accent';
  return <main className="min-h-screen bg-console-950 text-console-100 flex items-center justify-center p-6">
    <button onClick={toggleTheme} aria-label={theme === 'light' ? '切换到夜间模式' : '切换到日间模式'} className="absolute top-6 right-6 rounded-lg border border-console-700 p-2.5">
      {theme === 'light' ? <Moon size={18} /> : <Sun size={18} />}
    </button>
    <section className="w-full max-w-md bg-console-900 rounded-2xl border border-console-800 p-8 shadow-lg">
      <ShieldCheck className="text-accent mb-5" size={32} />
      <h1 className="text-2xl font-semibold tracking-tight">QQ Agent 控制台</h1>
      <p className="text-sm text-console-400 mt-2 mb-7">使用现有 AstrBot 管理员账号，查看任务并管理模型。</p>
      {bootstrapLoading ? <div role="status" className="flex items-center gap-2 py-10"><Loader2 className="animate-spin" size={18} />正在验证登录状态…</div> :
        <form onSubmit={submit} className="space-y-5">
          <label className="block text-sm">管理员用户名<input name="username" autoComplete="username" required maxLength={120} value={username} onChange={e => setUsername(e.target.value)} className={input} /></label>
          <label className="block text-sm">密码<input name="password" type="password" autoComplete="current-password" required maxLength={1000} value={password} onChange={e => setPassword(e.target.value)} className={input} /></label>
          <label className="block text-sm">动态验证码 <span className="text-console-500">（已启用双重验证时填写）</span><input name="code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} value={code} onChange={e => setCode(e.target.value)} className={input} /></label>
          {(error || bootstrapError) && <p role="alert" className="text-sm text-amber-400">{error || bootstrapError}</p>}
          <button type="submit" disabled={busy} className="w-full py-3 rounded-lg bg-accent text-console-950 font-semibold disabled:opacity-50">{busy ? '正在登录…' : '登录控制台'}</button>
        </form>}
      <button onClick={() => setMode('demo')} className="mt-6 text-xs text-console-500 hover:text-console-200">查看演示数据</button>
    </section>
  </main>;
};
