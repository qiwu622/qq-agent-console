import React, { useEffect, useRef, useId } from 'react';
import { X } from 'lucide-react';

// Global stack for handling nested Escape events and top dialog focus (Review 2 & 3)
const activeDialogStack: string[] = [];

const getFocusableElements = (container: HTMLElement): HTMLElement[] => {
  const selector =
    'button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"]):not([disabled])';
  const elements = Array.from(container.querySelectorAll<HTMLElement>(selector));
  return elements.filter((el) => {
    if (el.getAttribute('aria-hidden') === 'true') return false;
    return el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length > 0;
  });
};

interface ModalProps {
  isOpen: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  maxWidth?: 'sm' | 'md' | 'lg' | 'xl' | '2xl' | '4xl';
  description?: string;
}

export const Modal: React.FC<ModalProps> = ({
  isOpen,
  onClose,
  title,
  children,
  footer,
  maxWidth = 'lg',
  description,
}) => {
  const dialogId = useId();
  const titleId = `${dialogId}-title`;
  const containerRef = useRef<HTMLDivElement>(null);
  const previouslyFocusedElement = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!isOpen) return;

    // Save previous active element to restore later upon closing
    previouslyFocusedElement.current = document.activeElement as HTMLElement;
    activeDialogStack.push(dialogId);

    const handleKeyDown = (e: KeyboardEvent) => {
      // Only the topmost dialog in stack handles Escape and Tab
      if (activeDialogStack[activeDialogStack.length - 1] !== dialogId) {
        return;
      }

      if (e.key === 'Escape') {
        e.stopPropagation();
        e.preventDefault();
        onCloseRef.current();
      } else if (e.key === 'Tab' && containerRef.current) {
        const focusables = getFocusableElements(containerRef.current);
        if (focusables.length > 0) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];

          if (e.shiftKey) {
            if (document.activeElement === first || !containerRef.current.contains(document.activeElement)) {
              e.preventDefault();
              last.focus();
            }
          } else {
            if (document.activeElement === last || !containerRef.current.contains(document.activeElement)) {
              e.preventDefault();
              first.focus();
            }
          }
        } else {
          e.preventDefault();
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown, true);

    // Initial focus on open; cancelled on rapid close
    const rafId = requestAnimationFrame(() => {
      if (containerRef.current) {
        const focusables = getFocusableElements(containerRef.current);
        if (focusables.length > 0) {
          focusables[0].focus();
        } else {
          containerRef.current.focus();
        }
      }
    });

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener('keydown', handleKeyDown, true);
      const idx = activeDialogStack.lastIndexOf(dialogId);
      if (idx !== -1) {
        activeDialogStack.splice(idx, 1);
      }
      // Restore focus to previous active element
      if (previouslyFocusedElement.current && previouslyFocusedElement.current.focus) {
        previouslyFocusedElement.current.focus();
      }
    };
  }, [isOpen, dialogId]);

  if (!isOpen) return null;

  const maxWidthClasses = {
    sm: 'max-w-sm',
    md: 'max-w-md',
    lg: 'max-w-lg',
    xl: 'max-w-xl',
    '2xl': 'max-w-2xl',
    '4xl': 'max-w-4xl',
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-4 bg-black/75 backdrop-blur-xs animate-in fade-in duration-150"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
    >
      <div
        ref={containerRef}
        tabIndex={-1}
        className={`w-full min-w-0 ${maxWidthClasses[maxWidth]} bg-console-900 border border-console-700 rounded-lg shadow-2xl flex flex-col max-h-[calc(100dvh-2rem)] overflow-hidden focus:outline-none`}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-console-800 shrink-0">
          <div className="min-w-0 break-words">
            <h2 id={titleId} className="text-base font-semibold text-console-100">
              {title}
            </h2>
            {description && (
              <p className="text-xs text-console-400 mt-0.5">{description}</p>
            )}
          </div>
          <button
            onClick={() => onCloseRef.current()}
            className="shrink-0 ml-2 text-console-400 hover:text-content-strong p-1 rounded hover:bg-console-800 transition-colors"
            aria-label="关闭对话框 (Escape)"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Content */}
        <div className="console-scroll min-h-0 p-4 sm:p-5 overflow-y-auto space-y-4 text-sm text-console-200 break-words">
          {children}
        </div>

        {/* Footer */}
        {footer && (
          <div className="flex flex-wrap items-center justify-end gap-2 px-4 sm:px-5 py-3 border-t border-console-800 bg-console-950/60 shrink-0">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
};

interface DrawerProps {
  isOpen: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  width?: 'md' | 'lg' | 'xl';
}

export const Drawer: React.FC<DrawerProps> = ({
  isOpen,
  onClose,
  title,
  children,
  width = 'lg',
}) => {
  const drawerId = useId();
  const titleId = `${drawerId}-title`;
  const containerRef = useRef<HTMLDivElement>(null);
  const previouslyFocusedElement = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!isOpen) return;

    previouslyFocusedElement.current = document.activeElement as HTMLElement;
    activeDialogStack.push(drawerId);

    const handleKeyDown = (e: KeyboardEvent) => {
      // Only the topmost dialog in stack handles Escape and Tab
      if (activeDialogStack[activeDialogStack.length - 1] !== drawerId) {
        return;
      }

      if (e.key === 'Escape') {
        e.stopPropagation();
        e.preventDefault();
        onCloseRef.current();
      } else if (e.key === 'Tab' && containerRef.current) {
        const focusables = getFocusableElements(containerRef.current);
        if (focusables.length > 0) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];

          if (e.shiftKey) {
            if (document.activeElement === first || !containerRef.current.contains(document.activeElement)) {
              e.preventDefault();
              last.focus();
            }
          } else {
            if (document.activeElement === last || !containerRef.current.contains(document.activeElement)) {
              e.preventDefault();
              first.focus();
            }
          }
        } else {
          e.preventDefault();
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown, true);

    const rafId = requestAnimationFrame(() => {
      if (containerRef.current) {
        const focusables = getFocusableElements(containerRef.current);
        if (focusables.length > 0) {
          focusables[0].focus();
        } else {
          containerRef.current.focus();
        }
      }
    });

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener('keydown', handleKeyDown, true);
      const idx = activeDialogStack.lastIndexOf(drawerId);
      if (idx !== -1) {
        activeDialogStack.splice(idx, 1);
      }
      if (previouslyFocusedElement.current && previouslyFocusedElement.current.focus) {
        previouslyFocusedElement.current.focus();
      }
    };
  }, [isOpen, drawerId]);

  if (!isOpen) return null;

  const widthClasses = {
    md: 'max-w-md',
    lg: 'max-w-xl',
    xl: 'max-w-2xl',
  };

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/60 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
    >
      <div
        className="fixed inset-0"
        onClick={() => onCloseRef.current()}
        aria-hidden="true"
      />
      <div
        ref={containerRef}
        tabIndex={-1}
        className={`relative w-full ${widthClasses[width]} bg-console-900 border-l border-console-700 shadow-2xl flex flex-col h-full overflow-hidden z-10 focus:outline-none`}
      >
        <div className="flex items-center justify-between px-5 py-4 border-b border-console-800 shrink-0 bg-console-900">
          <h2 id={titleId} className="min-w-0 break-words text-base font-semibold text-console-100">
            {title}
          </h2>
          <button
            onClick={() => onCloseRef.current()}
            className="shrink-0 ml-2 text-console-400 hover:text-content-strong p-1 rounded hover:bg-console-800 transition-colors"
            aria-label="关闭抽屉 (Escape)"
          >
            <X className="w-5 h-5" />
          </button>
        </div>
        <div className="console-scroll min-h-0 p-4 sm:p-5 overflow-y-auto flex-1 space-y-4 text-sm text-console-200 break-words">
          {children}
        </div>
      </div>
    </div>
  );
};
