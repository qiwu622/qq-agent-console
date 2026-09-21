import React from 'react';
import { AlertCircle, Inbox, RefreshCcw } from 'lucide-react';
import { Button } from './Button';

interface EmptyStateProps {
  title: string;
  description: string;
  actionLabel?: string;
  onAction?: () => void;
  icon?: React.ReactNode;
  isError?: boolean;
}

export const EmptyState: React.FC<EmptyStateProps> = ({
  title,
  description,
  actionLabel,
  onAction,
  icon,
  isError = false,
}) => {
  return (
    <div className="flex flex-col items-center justify-center p-8 text-center rounded-lg border border-dashed border-console-800 bg-console-900/40 my-4">
      <div className="mb-3 text-console-400">
        {icon ? (
          icon
        ) : isError ? (
          <AlertCircle className="w-10 h-10 text-rose-400" />
        ) : (
          <Inbox className="w-10 h-10 text-console-500" />
        )}
      </div>
      <h3 className="text-sm font-semibold text-console-200 mb-1">{title}</h3>
      <p className="text-xs text-console-400 max-w-sm mb-4 leading-relaxed">
        {description}
      </p>
      {actionLabel && onAction && (
        <Button
          size="sm"
          variant={isError ? 'outline' : 'secondary'}
          onClick={onAction}
        >
          {isError && <RefreshCcw className="w-3.5 h-3.5 mr-1" />}
          {actionLabel}
        </Button>
      )}
    </div>
  );
};
