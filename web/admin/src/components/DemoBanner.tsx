import React from 'react';
import { useApp } from '../context/AppContext';
import { ShieldAlert, Radio, AlertCircle } from 'lucide-react';
import { Button } from './Button';

export const DemoBanner: React.FC = () => {
  const { mode, setMode, bootstrap, bootstrapError, bootstrapLoading } = useApp();

  if (mode === 'live') {
    const isConnected = !!bootstrap && !bootstrapError;
    const isError = !!bootstrapError;

    return (
      <div
        className={`border-b px-4 py-2 text-xs flex items-center justify-between flex-wrap gap-2 sticky top-0 z-40 ${
          isError
            ? 'bg-rose-950/80 border-rose-800/80 text-rose-200'
            : isConnected
            ? 'bg-emerald-950/70 border-emerald-800/80 text-emerald-200'
            : 'bg-console-900 border-console-750 text-console-300'
        }`}
        data-testid="mode-banner-live"
      >
        <div className="flex items-center gap-2">
          {bootstrapLoading ? (
            <span className="w-2 h-2 rounded-full bg-console-400 animate-ping shrink-0" />
          ) : isConnected ? (
            <span className="w-2 h-2 rounded-full bg-emerald-400 shrink-0" />
          ) : (
            <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
          )}

          <span className="font-semibold text-content-strong">生产环境 (Live)</span>
          <span className="text-console-300">
            {bootstrapLoading
              ? '· 正在连接后端 /admin/api/v1...'
              : bootstrap && isConnected
              ? `· 已连接生产实例 [${bootstrap.instance.id}]`
              : '· 后端未连接 / 状态未知（严格保持未连接状态，绝不回退至模拟数据）'}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={() => setMode('demo')}
            className="border-console-700 text-console-200 hover:bg-console-800 py-0.5 px-2 text-xs"
          >
            切换回演示环境
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div
      className="bg-amber-950/80 border-b border-amber-800/80 px-4 py-2 text-xs text-amber-200 flex items-center justify-between flex-wrap gap-2 sticky top-0 z-40"
      data-testid="mode-banner-demo"
    >
      <div className="flex items-center gap-2">
        <ShieldAlert className="w-4 h-4 text-amber-400 shrink-0" />
        <span className="font-semibold text-content-strong">
          演示数据，操作不会影响机器人
        </span>
      </div>

      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant="outline"
          onClick={() => setMode('live')}
          className="border-amber-700 text-amber-100 hover:bg-amber-900/50 py-0.5 px-2 text-xs"
          title="切换至同一源 /admin/api/v1 生产调用"
        >
          <Radio className="w-3.5 h-3.5 mr-1 text-emerald-400" />
          切换至生产 (Live)
        </Button>
      </div>
    </div>
  );
};
