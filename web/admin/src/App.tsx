import React, { useState } from 'react';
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
  if (mode === 'live' && !bootstrap) return <LoginView />;

  return (
    <div className="min-h-screen bg-console-950 text-console-100 flex flex-col font-sans">
      {/* Persistent Demo / Live Indicator Banner */}
      <DemoBanner />

      {/* Top Header */}
      <Header onToggleMobileSidebar={() => setMobileSidebarOpen(true)} />

      {/* Main Body */}
      <div className="flex-1 flex overflow-hidden">
        {/* Responsive Sidebar */}
        <Sidebar
          mobileOpen={mobileSidebarOpen}
          onCloseMobile={() => setMobileSidebarOpen(false)}
        />

        {/* Content Destination Area */}
        <main className="flex-1 overflow-y-auto px-4 sm:px-6 lg:px-8 py-6 max-w-7xl w-full mx-auto">
          {activeTab === 'workbench' && <WorkbenchView />}
          {activeTab === 'tasks' && <TasksView />}
          {activeTab === 'conversations' && <ConversationsView />}
          {activeTab === 'devices' && <DevicesView />}
          {activeTab === 'models' && <ModelsView />}
          {activeTab === 'knowledge' && <KnowledgeView />}
          {activeTab === 'system' && <SystemView />}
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
