import React from 'react';
import { Loader2 } from 'lucide-react';

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'danger' | 'ghost' | 'outline';
  size?: 'sm' | 'md' | 'lg';
  loading?: boolean;
  disabledReason?: string;
}

export const Button: React.FC<ButtonProps> = ({
  children,
  variant = 'secondary',
  size = 'md',
  loading = false,
  disabled = false,
  disabledReason,
  className = '',
  ...props
}) => {
  const baseStyles =
    'inline-flex items-center justify-center font-medium rounded transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:opacity-50 disabled:cursor-not-allowed select-none';

  const sizeStyles = {
    sm: 'text-xs px-2.5 py-1.5 gap-1.5',
    md: 'text-sm px-3.5 py-2 gap-2',
    lg: 'text-base px-4 py-2.5 gap-2.5',
  };

  const variantStyles = {
    primary: 'bg-accent hover:bg-accent-hover text-white shadow-sm border border-accent',
    secondary: 'bg-console-800 hover:bg-console-750 text-console-100 border border-console-700',
    danger: 'bg-rose-950/80 hover:bg-rose-900/90 text-rose-200 border border-rose-800/80',
    outline: 'bg-transparent hover:bg-console-850 text-console-200 border border-console-700',
    ghost: 'bg-transparent hover:bg-console-800 text-console-300 hover:text-content-strong',
  };

  return (
    <button
      {...props}
      disabled={disabled || loading}
      title={disabled ? disabledReason : props.title}
      className={`${baseStyles} ${sizeStyles[size]} ${variantStyles[variant]} ${className}`}
    >
      {loading && <Loader2 className="w-4 h-4 animate-spin text-current shrink-0" />}
      {children}
    </button>
  );
};
