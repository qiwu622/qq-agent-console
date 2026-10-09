import React, { useEffect, useRef } from 'react';
import { useApp, NavigationTab } from '../context/AppContext';
import {
  LayoutDashboard,
  CheckSquare,
  MessageSquare,
  Cpu,
  Boxes,
  Database,
  Settings,
  X,
} from 'lucide-react';

interface SidebarProps {
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

interface NavItem {
  key: NavigationTab;
  label: string;
  subLabel: string;
  icon: React.ComponentType<{ className?: string }>;
}

const NAV_ITEMS: NavItem[] = [
  { key: 'workbench', label: '工作台', subLabel: 'Workbench', icon: LayoutDashboard },
  { key: 'tasks', label: '任务', subLabel: 'Tasks', icon: CheckSquare },
  { key: 'conversations', label: '会话', subLabel: 'Conversations', icon: MessageSquare },
  { key: 'devices', label: '设备与执行器', subLabel: 'Devices & Nodes', icon: Cpu },
  { key: 'models', label: '模型与行为', subLabel: 'Models & Harness', icon: Boxes },
  { key: 'knowledge', label: '记忆与资料', subLabel: 'Memory & Docs', icon: Database },
  { key: 'system', label: '系统', subLabel: 'System & Audit', icon: Settings },
];

export const Sidebar: React.FC<SidebarProps> = ({ mobileOpen, onCloseMobile }) => {
  const { activeTab, setActiveTab, mode, bootstrap } = useApp();
  const mobileRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!mobileOpen) return;
    const previous = document.activeElement as HTMLElement | null;
    const frame = requestAnimationFrame(() => mobileRef.current?.querySelector<HTMLButtonElement>('button')?.focus());
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onCloseMobile(); }
      if (event.key === 'Tab') {
        const buttons = mobileRef.current?.querySelectorAll<HTMLButtonElement>('button');
        if (!buttons?.length) return;
        const first = buttons[0], last = buttons[buttons.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    window.addEventListener('keydown', keydown);
    return () => { cancelAnimationFrame(frame); window.removeEventListener('keydown', keydown); previous?.focus(); };
  }, [mobileOpen, onCloseMobile]);

  const handleNav = (tab: NavigationTab) => {
    setActiveTab(tab);
    onCloseMobile();
  };

  const navContent = (
    <div className="flex flex-col h-full bg-console-900 border-r border-console-800">
      {/* Sidebar Header (for mobile drawer) */}
      <div className="md:hidden flex items-center justify-between p-4 border-b border-console-800">
        <span className="text-sm font-semibold text-console-200">功能导航</span>
        <button
          onClick={onCloseMobile}
          className="text-console-400 hover:text-content-strong p-1 rounded"
          aria-label="关闭导航抽屉"
        >
          <X className="w-5 h-5" />
        </button>
      </div>

      {/* Navigation List */}
      <nav className="console-scroll flex-1 min-h-0 py-3 px-2 space-y-1 overflow-y-auto" aria-label="控制台主要导航">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const isActive = activeTab === item.key;
          return (
            <button
              key={item.key}
              onClick={() => handleNav(item.key)}
              data-testid={`nav-item-${item.key}`}
              aria-current={isActive ? 'page' : undefined}
              className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-md text-left text-sm font-medium transition-colors ${
                isActive
                  ? 'bg-accent/15 text-accent border border-accent/30 font-semibold'
                  : 'text-console-300 hover:bg-console-800 hover:text-content-strong border border-transparent'
              }`}
            >
              <Icon
                className={`w-4 h-4 shrink-0 ${
                  isActive ? 'text-accent' : 'text-console-400'
                }`}
              />
              <div className="flex flex-col min-w-0">
                <span className="truncate">{item.label}</span>
                <span className="text-[11px] text-console-500 font-mono tracking-tight -mt-0.5">
                  {item.subLabel}
                </span>
              </div>
            </button>
          );
        })}
      </nav>

      {/* Footer / Truthful Status (Review point 6) */}
      <div className="shrink-0 p-3 border-t border-console-800 text-[11px] text-console-400 space-y-1">
        <div className="flex items-center justify-between">
          <span className="text-console-500">控制台版本:</span>
          <span className="font-mono text-console-300">{bootstrap?.instance.version || '尚未读取'}</span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-console-500">运行模式:</span>
          <span
            className={`font-mono font-medium ${
              mode === 'live'
                ? bootstrap
                  ? 'text-emerald-400'
                  : 'text-rose-400'
                : 'text-amber-400'
            }`}
          >
            {mode === 'live' ? (bootstrap ? 'Live (已连通)' : 'Live (未连接)') : 'Demo (演示仿真)'}
          </span>
        </div>
        {bootstrap && (
          <div className="flex items-center justify-between text-[10px] text-console-500 font-mono">
            <span>后端实例:</span>
            <span className="text-console-300 truncate max-w-[100px]">{bootstrap.instance.id}</span>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop static sidebar */}
      <aside className="hidden md:block w-56 lg:w-60 shrink-0 min-h-0 h-full">
        {navContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div
          className="md:hidden fixed inset-0 z-50 bg-black/70 backdrop-blur-xs flex"
          role="dialog"
          aria-modal="true"
          aria-label="手机端导航抽屉"
        >
          <div ref={mobileRef} className="w-64 max-w-[80vw] h-full shadow-2xl">
            {navContent}
          </div>
          <div className="flex-1" onClick={onCloseMobile} aria-hidden="true" />
        </div>
      )}
    </>
  );
};
