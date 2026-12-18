import React, { useCallback, useEffect, useRef, useState } from 'react';
import TopPanel from './components/TopPanel/TopPanel';
import HeaderBar from './components/Header/Header';
import Body from './components/common/Body';
import GradingScreen from './components/Grading/GradingScreen';
import CoursePrepScreen from './components/CoursePrep/CoursePrepScreen';
import Footer from './components/Footer/Footer';
import ReportPanel from './components/ReportPanel';
import ServicesScreen from './components/Services/ServicesScreen';
import ConfigScreen from './components/Settings/ConfigScreen';
import SetupScreen from './components/Settings/SetupScreen';
import HistoryPanel from './components/History/HistoryPanel';
import SetupAssistant from './components/assistant/SetupAssistant';
import './App.css';
import './assets/css/HeaderBar.css';
import MetricsPoller from './components/common/MetricsPoller';
import { pingBackend } from './services/api';
import { isServiceManagerAvailable, useReloadOnBackendRestart, useServices } from './services/serviceManager';
import { useSetup } from './services/setupManager';
import { useFirstRun } from './services/firstRunManager';
import { isActing, isRunning, needsWork } from './services/setupStatus';
import { useVideoPipelineMonitor } from "../src/redux/videoMonitor";
import { useAudioPipeline } from './redux/useAudioPipeline';
import { useSessionAbortBeacon } from './redux/useSessionAbortBeacon';
import { useStageDrivenChain } from './redux/useStageDrivenChain';
import { useTranslation } from 'react-i18next';
import { useFeatureConfig } from './hooks/useFeatureConfig';
import { FeatureGuard } from './utils/featureGuards';
  
const App: React.FC = () => {
  const { t } = useTranslation();
  const [backendStatus, setBackendStatus] = useState<'checking' | 'available' | 'unavailable'>('checking');
  const [activeScreen, setActiveScreen] = useState<'main' | 'content-search' | 'grading' | 'course-prep' | 'services' | 'config' | 'setup'>('main');
  const [isReportOpen, setIsReportOpen] = useState(false);
  // Both slide over the workspace rather than replacing it, so looking up last
  // week's class does not take the teacher away from the one recording now.
  const [isHistoryOpen, setIsHistoryOpen] = useState(false);
  const [focusTarget, setFocusTarget] = useState<string | null>(null);
  useVideoPipelineMonitor();
  // Both pipelines are driven from here, not from the panels that display them,
  // so they keep running while the user moves around the UI.
  useAudioPipeline();
  // Closes out the session in the history if the page goes away mid-run.
  useSessionAbortBeacon();

  // Load feature configuration
  const { guard, loaded: featuresLoaded, loading: featuresLoading, error: featuresError } = useFeatureConfig();

  // Starts segmentation and then the report off the backend's stage table.
  // Here rather than in LeftPanel, where the old trigger lived, because the
  // chain has to keep running whatever the user is looking at.
  useStageDrivenChain(guard);

  // Check if any main features are enabled
  const hasMainFeatures = featuresLoaded && guard ?
    guard.hasAnyFeatureForScreen('main') :
    true; // Default to true during loading

  // Auto-switch to content-search or grading screen if only those features are enabled
  useEffect(() => {
    if (!featuresLoaded || !guard) return;

    const hasMainFeature = guard.hasAnyFeatureForScreen('main');
    const hasContentSearchFeature = guard.hasAnyFeatureForScreen('content_search');
    const hasGradingFeature = guard.hasAnyFeatureForScreen('grading');
    const hasCoursePrepFeature = guard.hasAnyFeatureForScreen('course_prep');

    // If main features are disabled, auto-switch based on what's available
    if (!hasMainFeature) {
      // Prefer content-search if available (grading can coexist)
      if (hasContentSearchFeature) {
        console.log('📋 Main features disabled, content-search enabled - auto-switching to content-search screen');
        setActiveScreen('content-search');
      }
      // Only switch to grading if content-search is not available
      else if (hasGradingFeature) {
        console.log('📝 Only grading feature enabled - auto-switching to grading screen');
        setActiveScreen('grading');
      }
      else if (hasCoursePrepFeature) {
        setActiveScreen('course-prep');
      }
    }
  }, [featuresLoaded, guard]);
  // Electron-only screens that replace the whole body rather than sitting
  // inside the normal main/content-search/grading layout.
  const isToolScreen = activeScreen === 'services' || activeScreen === 'config' || activeScreen === 'setup';

  // A screen can be opened pointing at one row — a setup step id, or a config
  // field path. Cleared by any other navigation so it never fires twice.
  const openScreen = (screen: typeof activeScreen, target?: string) => {
    setActiveScreen(screen);
    setFocusTarget(target ?? null);
  };

  const renderToolScreen = (screen: typeof activeScreen) => {
    if (screen === 'config') return <ConfigScreen onOpenScreen={openScreen} focusPath={focusTarget} />;
    if (screen === 'setup') return <SetupScreen onOpenScreen={openScreen} />;
    if (screen === 'services') return <ServicesScreen onOpenSetup={() => openScreen('setup')} />;
    return null;
  };

  // Setup is the landing screen whenever anything still needs doing, so a
  // machine with broken prerequisites is told what is wrong instead of being
  // dropped on Services to watch a start fail. Services is only the right
  // landing spot when there is nothing to fix and the backend could run.
  const { services: managedServices } = useServices();
  const { steps: setupSteps } = useSetup();
  // The first-run wizard's flow, run by the main process on a machine that
  // has never been set up. Closed for this session once the user leaves it
  // for another screen or finishes.
  const { snapshot: firstRunSnapshot, send: sendFirstRun } = useFirstRun();
  const [wizardClosed, setWizardClosed] = useState(false);
  const wizardSnapshot =
    firstRunSnapshot?.active && firstRunSnapshot.phase !== 'manual' && !wizardClosed ? firstRunSnapshot : null;
  // "Set up manually" hands over to the Setup screen.
  const manualChosen = !!firstRunSnapshot?.active && firstRunSnapshot.phase === 'manual';
  useEffect(() => {
    if (manualChosen) setActiveScreen('setup');
  }, [manualChosen]);
  const backendService = managedServices.find((service) => service.id === 'backend');
  // Everything below — the session, the transcript, the recording flags — belongs
  // to one backend process. Restarting it from Services or Configuration
  // invalidates all of it, so start the page over rather than leave a session
  // on screen that the new backend has never heard of.
  useReloadOnBackendRestart(backendService);
  const setupChecked = setupSteps.some((step) => step.status !== 'unknown');
  const setupNeedsAttention = setupSteps.some(needsWork);
  // The app repairs a broken setup by itself at launch, so show it at work.
  const setupActing = setupSteps.some(isActing);
  // Latched for the session: between two steps nothing is acting for a moment,
  // and a step that failed is best explained on Setup, where its row says why.
  const [setupShown, setSetupShown] = useState(false);
  useEffect(() => {
    if (setupActing) setSetupShown(true);
  }, [setupActing]);
  const setupRunning = setupSteps.some(isRunning);
  // Not `runnable` alone: the interpreter exists seconds into creating the
  // environment, while pip runs for minutes after. Handing over to Services
  // then showed a Start button for an environment still being built.
  const repairing = setupActing || (setupShown && (setupNeedsAttention || setupRunning));
  const landingScreen =
    !repairing && setupChecked && !setupNeedsAttention && backendService?.runnable !== false ? 'services' : 'setup';
  // The menu's count on Setup, so a problem is visible from every screen.
  const setupAttention = setupSteps.filter(needsWork).length;

  // Memoised so the effects below can depend on it by name without re-running on
  // every render.
  const checkBackendHealth = useCallback(async () => {
    try {
      const isHealthy = await pingBackend();

      if (isHealthy) {
        setBackendStatus('available');
        return;
      }

      setBackendStatus('unavailable');
    } catch {
      setBackendStatus('unavailable');
    }
  }, []);

  useEffect(() => {
    checkBackendHealth();
  }, [checkBackendHealth]);

  useEffect(() => {
    if (backendStatus === 'available') return;

    const interval = setInterval(checkBackendHealth, 5000);
    return () => clearInterval(interval);
  }, [backendStatus, checkBackendHealth]);

  // backendStatus is read by the effect below but must not trigger it: that
  // effect exists to react to the managed service changing, and listing our own
  // ping result as a dependency would make every result schedule another ping.
  const backendStatusRef = useRef(backendStatus);
  useEffect(() => {
    backendStatusRef.current = backendStatus;
  }, [backendStatus]);

  // The managed backend reports health faster than the poll above, and keeps
  // reporting it after we go available — so stopping it re-checks immediately
  // instead of leaving a dead UI. Ping stays the authority: VITE_API_BASE_URL
  // may point somewhere the local probe knows nothing about.
  const backendServiceStatus = backendService?.status;
  useEffect(() => {
    if (!isServiceManagerAvailable() || !backendServiceStatus) return;
    // uvicorn binds the port before it can serve, so the first ping can block
    // for its full timeout on the startup spinner. The snapshot already knows.
    if (backendStatusRef.current === 'checking' && backendServiceStatus !== 'healthy') {
      setBackendStatus('unavailable');
      return;
    }
    checkBackendHealth();
  }, [backendServiceStatus, checkBackendHealth]);


  // The setup assistant takes the whole window while the main process runs
  // the first-run flow, ahead of everything else here.
  if (wizardSnapshot) {
    return (
      <SetupAssistant
        snapshot={wizardSnapshot}
        send={sendFirstRun}
        onOpenScreen={(screen, target) => {
          setWizardClosed(true);
          openScreen(screen, target);
        }}
        onFinish={() => setWizardClosed(true)}
      />
    );
  }

  if (backendStatus === 'checking') {
    return (
      <div className="app-loading">
        <div className="loading-content">
          <div className="app-spinner" />
          <h2>{t('app.checkingBackendTitle')}</h2>
          <p>{t('app.checkingBackendMessage')}</p>
        </div>
      </div>
    );
  }

  if (backendStatus === 'unavailable') {
    // In Electron the backend can be started from here, so show the service
    // manager instead of a dead end. Health polling flips this screen away once
    // the backend answers.
    if (isServiceManagerAvailable()) {
      const screen = isToolScreen ? activeScreen : landingScreen;
      return (
        <div className="app">
          <TopPanel
            activeScreen={screen}
            setActiveScreen={openScreen}
            // No features are known until the backend answers, so every
            // feature-gated nav entry renders disabled.
            featureGuard={new FeatureGuard([])}
            hasMainFeatures={false}
            setupAttention={setupAttention}
          />
          <div className="main-content">{renderToolScreen(screen)}</div>
          <Footer />
        </div>
      );
    }

    // DEPRECATED(webui): browser-only dead end, remove after 2027.0.0.
    return (
      <div className="app-error">
        <div className="error-content">
          <h1>{t('app.backendUnavailableTitle')}</h1>
          <p>
            {t('app.backendUnavailableMessage')}
          </p>
        </div>
      </div>
    );
  }

  // Wait for features to load before rendering main UI
  if (featuresLoading || !featuresLoaded) {
    return (
      <div className="app-loading">
        <div className="loading-content">
          <div className="app-spinner" />
          <h2>{t('app.loadingConfigTitle')}</h2>
          <p>{t('app.loadingConfigMessage')}</p>
        </div>
      </div>
    );
  }

  if (featuresError) {
    return (
      <div className="app-error">
        <div className="error-content">
          <h1>{t('app.configErrorTitle')}</h1>
          <p>{featuresError}</p>
          <p>{t('app.configErrorMessage')}</p>
        </div>
      </div>
    );
  }


  return (
    <div className="app">
      <MetricsPoller />
      <TopPanel
        activeScreen={activeScreen}
        setActiveScreen={openScreen}
        featureGuard={guard}
        hasMainFeatures={hasMainFeatures}
        setupAttention={setupAttention}
      />
      <div style={{ display: activeScreen === 'main' ? 'contents' : 'none' }}>
        <HeaderBar
          featureGuard={guard}
          onViewReport={() => setIsReportOpen(true)}
          onViewHistory={() => setIsHistoryOpen(true)}
        />
      </div>
      {activeScreen === 'content-search' && (
        <div className="content-search-subheader">
          <span>{t('contentSearch.subtitle')}</span>
        </div>
      )}
      <div style={{ display: activeScreen === 'grading' || activeScreen === 'course-prep' || isToolScreen ? 'none' : 'contents' }}>
        <div className="main-content">
          <Body activeScreen={isToolScreen || activeScreen === 'course-prep' ? 'main' : activeScreen} featureGuard={guard} hasMainFeatures={hasMainFeatures}
            onOpenConfig={(path) => openScreen('config', path)} />
        </div>
      </div>
      {activeScreen === 'grading' && (
        <>
          <div className="main-content">
            <GradingScreen />
          </div>
        </>
      )}
      {activeScreen === 'course-prep' && (
        <div className="main-content">
          <CoursePrepScreen />
        </div>
      )}
      {isToolScreen && <div className="main-content">{renderToolScreen(activeScreen)}</div>}
      <Footer />
      
      {/* Report Panel */}
      <ReportPanel
        isOpen={isReportOpen}
        onClose={() => setIsReportOpen(false)}
        featureGuard={guard}
      />

      {/* Session history — same slide-over surface as the report panel. */}
      <HistoryPanel isOpen={isHistoryOpen} onClose={() => setIsHistoryOpen(false)} />
    </div>
  );
};

export default App;