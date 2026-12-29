import React, { useState } from 'react';
import { Sidebar } from '@/components/layout/Sidebar';
import { Header } from '@/components/layout/Header';
import { UrlWorkspaceView } from '@/features/url_workspace/UrlWorkspaceView';
import { OutputsStudioView } from '@/features/outputs/OutputsStudioView';
import { OverviewView } from '@/features/overview/OverviewView';
import { DiscoveryView } from '@/features/discovery/DiscoveryView';
import { IntelligenceView } from '@/features/intelligence/IntelligenceView';
import { SelectionView } from '@/features/selection/SelectionView';
import { ProductionView } from '@/features/production/ProductionView';
import { DistributionView } from '@/features/distribution/DistributionView';
import { OrchestrationView } from '@/features/orchestration/OrchestrationView';
import { AnalyticsView } from '@/features/analytics/AnalyticsView';
import { ModulePlaceholderView } from '@/features/placeholders/ModulePlaceholderView';
import { ChannelsView } from '@/features/channels/ChannelsView';
import { useSystemHealth } from '@/hooks/useSystemHealth';
import { NavigationSection } from '@/types';

const VALID_SECTIONS: NavigationSection[] = [
  'overview',
  'url_workspace',
  'outputs',
  'channels',
  'discovery',
  'intelligence',
  'selection',
  'production',
  'distribution',
  'orchestration',
  'analytics',
];

function resolveInitialSection(explicit?: NavigationSection): NavigationSection {
  if (explicit) return explicit;
  if (typeof window !== 'undefined') {
    const slug = window.location.pathname.replace(/^\/+|\/+$/g, '').toLowerCase();
    if (VALID_SECTIONS.includes(slug as NavigationSection)) {
      return slug as NavigationSection;
    }
  }
  return 'overview';
}

export const App: React.FC<{ initialSection?: NavigationSection }> = ({
  initialSection,
}) => {
  const [currentSection, setCurrentSection] = useState<NavigationSection>(() =>
    resolveInitialSection(initialSection)
  );
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(false);

  const handleSelectSection = (section: NavigationSection) => {
    setCurrentSection(section);
    if (typeof window !== 'undefined') {
      const targetPath = section === 'overview' ? '/' : `/${section}`;
      if (window.location.pathname !== targetPath) {
        window.history.replaceState({}, document.title, targetPath);
      }
    }
  };

  const {
    connectionState,
    liveness,
    readiness,
    errorMessage,
    isChecking,
    lastChecked,
    refresh,
  } = useSystemHealth(12000);

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-vantyx-bg text-vantyx-textPrimary">
      {/* Collapsible Left Navigation Sidebar */}
      <Sidebar
        currentSection={currentSection}
        onSelectSection={handleSelectSection}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed(!sidebarCollapsed)}
        connectionState={connectionState}
      />

      {/* Main Content Workspace */}
      <div className="flex flex-1 flex-col overflow-hidden">
        {/* Workspace Top Header */}
        <Header
          currentSection={currentSection}
          connectionState={connectionState}
          isChecking={isChecking}
          onRefresh={refresh}
          lastChecked={lastChecked}
        />

        {/* Central Workspace Scroll Area */}
        <main className="flex-1 overflow-y-auto px-8 py-8">
          {currentSection === 'url_workspace' && (
            <UrlWorkspaceView onNavigate={handleSelectSection} />
          )}
          {currentSection === 'outputs' && (
            <OutputsStudioView onNavigate={handleSelectSection} />
          )}
          {currentSection === 'channels' && <ChannelsView />}
          {currentSection === 'overview' && (
            <OverviewView
              connectionState={connectionState}
              liveness={liveness}
              readiness={readiness}
              errorMessage={errorMessage}
            />
          )}
          {currentSection === 'discovery' && <DiscoveryView />}
          {currentSection === 'intelligence' && <IntelligenceView />}
          {currentSection === 'selection' && <SelectionView />}
          {currentSection === 'production' && <ProductionView />}
          {currentSection === 'distribution' && <DistributionView />}
          {currentSection === 'orchestration' && <OrchestrationView />}
          {currentSection === 'analytics' && <AnalyticsView />}
          {currentSection !== 'url_workspace' &&
            currentSection !== 'outputs' &&
            currentSection !== 'channels' &&
            currentSection !== 'overview' &&
            currentSection !== 'discovery' &&
            currentSection !== 'intelligence' &&
            currentSection !== 'selection' &&
            currentSection !== 'production' &&
            currentSection !== 'distribution' &&
            currentSection !== 'orchestration' &&
            currentSection !== 'analytics' && (
              <ModulePlaceholderView section={currentSection} />
            )}
        </main>
      </div>
    </div>
  );
};

export default App;
