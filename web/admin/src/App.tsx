import React, { useEffect, useRef, useState } from 'react';
import { AppProvider, useApp } from './context/AppContext';
import { ThemeProvider } from './context/ThemeContext';
import { DemoBanner } from './components/DemoBanner';
import { Header } from './components/Header';
import { Sidebar } from './components/Sidebar';
import { ToastContainer } from './components/Toast';

import { WorkbenchView } from './views/WorkbenchView';
import { TasksView } from './views/TasksView';
import { ConversationsView } from './views/ConversationsView';
import { DevicesView } from './views/DevicesView';
import { ModelsView } from './views/ModelsView';
import { KnowledgeView } from './views/KnowledgeView';
import { SystemView } from './views/SystemView';
import { LoginView } from './views/LoginView';

const MainLayout: React.FC = () => {
  const { activeTab, mode, bootstrap } = useApp();
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const mainRef = useRef<HTMLElement>(null);
  useEffect(() => { mainRef.current?.scrollTo({ top: 0 }); }, [activeTab, mode]);
  if (mode === 'live' && !bootstrap) return <LoginView />;

  return (
    <div className="console-shell bg-console-950 text-console-100 flex flex-col font-sans">
      {/* Persistent Demo / Live Indicator Banner */}
      <DemoBanner />

      {/* Top Header */}
      <Header onToggleMobileSidebar={() => setMobileSidebarOpen(true)} />

      {/* Main Body */}
      <div className="flex-1 flex min-h-0 min-w-0 overflow-hidden">
        {/* Responsive Sidebar */}
        <Sidebar
          mobileOpen={mobileSidebarOpen}
          onCloseMobile={() => setMobileSidebarOpen(false)}
        />

        {/* Content Destination Area */}
        <main ref={mainRef} id="main-content" tabIndex={-1} className="console-scroll flex-1 min-h-0 min-w-0 overflow-y-auto overflow-x-hidden" aria-label="控制台内容">
          <div className="px-4 sm:px-6 lg:px-8 py-6 max-w-7xl w-full mx-auto">
          {activeTab === 'workbench' && <WorkbenchView />}
          {activeTab === 'tasks' && <TasksView />}
          {activeTab === 'conversations' && <ConversationsView />}
          {activeTab === 'devices' && <DevicesView />}
          {activeTab === 'models' && <ModelsView />}
          {activeTab === 'knowledge' && <KnowledgeView />}
          {activeTab === 'system' && <SystemView />}
          </div>
        </main>
      </div>

      {/* Toast Notification Container */}
      <ToastContainer />
    </div>
  );
};

export const App: React.FC = () => {
  return (
    <ThemeProvider>
      <AppProvider>
        <MainLayout />
      </AppProvider>
    </ThemeProvider>
  );
};

export default App;
