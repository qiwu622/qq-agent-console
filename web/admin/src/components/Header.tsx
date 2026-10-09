import React from 'react';
import { useApp } from '../context/AppContext';
import { Menu, Terminal, Shield, RefreshCw, Moon, Sun } from 'lucide-react';
import { useTheme } from '../context/ThemeContext';
import { Badge } from './Badge';
import { HttpTransport } from '../api/transport';

interface HeaderProps {
  onToggleMobileSidebar: () => void;
}

export const Header: React.FC<HeaderProps> = ({ onToggleMobileSidebar }) => {
  const { bootstrap, refreshBootstrap, bootstrapLoading, transport, mode, addToast } = useApp();
  const { theme, toggleTheme } = useTheme();

  const formattedUptime = bootstrap
    ? `${Math.floor(bootstrap.instance.uptimeSeconds / 3600)}h ${Math.floor(
        (bootstrap.instance.uptimeSeconds % 3600) / 60
      )}m`
    : '--';

  return (
    <header className="h-14 bg-console-900 border-b border-console-800 px-4 flex items-center justify-between shrink-0 z-30">
      <div className="flex items-center gap-2 sm:gap-3 min-w-0">
        {/* Mobile menu trigger */}
        <button
          onClick={onToggleMobileSidebar}
          className="md:hidden p-1.5 rounded text-console-400 hover:text-content-strong hover:bg-console-800 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          aria-label="打开侧边导航菜单"
        >
          <Menu className="w-5 h-5" />
        </button>

        <div className="flex items-center gap-2.5 min-w-0">
          <div className="hidden sm:flex shrink-0 w-7 h-7 rounded bg-accent/20 border border-accent/40 items-center justify-center text-accent">
            <Terminal className="w-4 h-4" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-semibold tracking-wide text-console-100 truncate">
                QQ Agent 控制台
              </h1>
              {bootstrap && (
                <span className="hidden sm:inline text-xs px-1.5 py-0.2 rounded bg-console-800 text-console-400 font-mono">
                  {bootstrap.instance.version}
                </span>
              )}
            </div>
          </div>
        </div>
      </div>

      <div className="flex items-center gap-1.5 sm:gap-3 shrink-0">
        {mode === 'live' && bootstrap && <button className="text-xs text-console-400 hover:text-console-100" onClick={async () => {
          try { if (transport instanceof HttpTransport) await transport.logout(); await refreshBootstrap(); }
          catch (e: any) { addToast({ type: 'error', message: e.message || '退出失败' }); }
        }}>退出登录</button>}
        {/* Node & Uptime */}
        <div className="hidden lg:flex items-center gap-3 text-xs text-console-400 border-r border-console-800 pr-3">
          <div className="flex items-center gap-1.5">
            <span className="text-console-500">实例:</span>
            <span className="font-mono text-console-300">
              {bootstrap ? bootstrap.instance.id : '未连接'}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <span className="text-console-500">运行:</span>
            <span className="font-mono text-console-300">{formattedUptime}</span>
          </div>
        </div>

        {/* Role */}
        <div className="hidden sm:flex items-center gap-1.5">
          <Shield className="w-3.5 h-3.5 text-console-400" />
          {bootstrap ? (
            <Badge variant={bootstrap.role === 'admin' ? 'accent' : 'neutral'}>
              {bootstrap.role === 'admin' ? '管理员 (admin)' : '访客 (viewer)'}
            </Badge>
          ) : (
            <Badge variant="neutral">未授权 / 断开</Badge>
          )}
        </div>

        <button
          type="button"
          onClick={toggleTheme}
          className="p-2 inline-flex items-center gap-1.5 text-console-300 hover:text-content-strong rounded hover:bg-console-800 transition-colors"
          title={theme === 'light' ? '切换到夜间模式' : '切换到日间模式'}
          aria-label={theme === 'light' ? '切换到夜间模式' : '切换到日间模式'}
          aria-pressed={theme === 'dark'}
          data-testid="theme-toggle"
        >
          {theme === 'light' ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}
          <span className="hidden xl:inline text-xs">{theme === 'light' ? '夜间模式' : '日间模式'}</span>
        </button>

        {/* Refresh */}
        <button
          onClick={() => refreshBootstrap()}
          disabled={bootstrapLoading}
          className="p-1.5 text-console-400 hover:text-content-strong rounded hover:bg-console-800 transition-colors disabled:opacity-50"
          title="刷新系统状态上下文"
          aria-label="刷新系统状态上下文"
        >
          <RefreshCw className={`w-4 h-4 ${bootstrapLoading ? 'animate-spin' : ''}`} />
        </button>
      </div>
    </header>
  );
};
