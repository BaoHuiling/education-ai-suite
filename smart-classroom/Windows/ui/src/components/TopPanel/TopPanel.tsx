import React, { useRef, useState, useEffect } from 'react';
import '../../assets/css/TopPanel.css';
import BrandSlot from '../../assets/images/BrandSlot.svg';
import LanguageSwitcher from '../LanguageSwitcher';
import { useTranslation } from 'react-i18next';
import { isServiceManagerAvailable } from '../../services/serviceManager';
import type { FeatureGuard } from '../../utils/featureGuards';

type Screen = 'main' | 'content-search' | 'grading' | 'course-prep' | 'services' | 'config' | 'setup';

interface TopPanelProps {
  activeScreen: Screen;
  setActiveScreen: (screen: Screen) => void;
  featureGuard: FeatureGuard;
  hasMainFeatures: boolean;
  /** Setup checks that need fixing, counted on the menu so they show from every screen. */
  setupAttention?: number;
}

const TopPanel: React.FC<TopPanelProps> = ({
  activeScreen,
  setActiveScreen,
  featureGuard,
  hasMainFeatures,
  setupAttention = 0
}) => {
  const navMenuRef = useRef<HTMLDivElement>(null);
  const navToggleRef = useRef<HTMLButtonElement>(null);
  const { t } = useTranslation();
  const [isNavMenuOpen, setIsNavMenuOpen] = useState(false);

  const isElectron = !!window.electronAPI?.isElectron;
  const hasServiceManager = isServiceManagerAvailable();
  // Show Content Search UI if either content_search OR qa feature is enabled
  const hasContentSearchFeatures = featureGuard.hasFeature('content_search') || featureGuard.hasFeature('qa');
  const hasGradingFeature = featureGuard.hasFeature('grading');
  const hasCoursePrepFeature = featureGuard.hasFeature('course_prep');

  // Close nav menu when clicking outside
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (navMenuRef.current && !navMenuRef.current.contains(event.target as Node)) {
        setIsNavMenuOpen(false);
      }
    };

    if (isNavMenuOpen) {
      document.addEventListener('mousedown', handleClickOutside);
    }

    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
    };
  }, [isNavMenuOpen]);

  const toggleNavMenu = () => {
    setIsNavMenuOpen(!isNavMenuOpen);
  };

  const handleNavItemClick = (action: () => void) => {
    action();
    setIsNavMenuOpen(false);
  };

  // Electron only: open the native application menu (File/Edit/View/Window).
  // Anchored under the hamburger toggle. Using the still-visible toggle 
  // makes the native menu appear where the dropdown was.
  const openAppMenu = () => {
    const rect = navToggleRef.current?.getBoundingClientRect();
    window.electronAPI?.popupMenu(
      rect ? { x: rect.left, y: rect.bottom + 8 } : undefined
    );
  };

  // Reusable navigation menu component
  const renderNavMenu = () => (
    <div className="nav-menu-container" ref={navMenuRef}>
      <button
        ref={navToggleRef}
        className="nav-menu-toggle"
        onClick={toggleNavMenu}
        aria-label={t('menu.toggle', 'Toggle menu')}
        title={t('menu.toggle', 'Toggle menu')}
      >
        <span className="hamburger-icon">
          <span></span>
          <span></span>
          <span></span>
        </span>
        {hasServiceManager && setupAttention > 0 && <span className="nav-menu-dot" aria-hidden="true" />}
      </button>
      {isNavMenuOpen && (
        <div className="nav-menu-dropdown">
          <div className="nav-menu-header">
            <span>{t('menu.navigation', 'Navigation')}</span>
          </div>
          <ul className="nav-menu-list">
            <li
              className={`${activeScreen === 'main' ? 'active' : ''} ${!hasMainFeatures ? 'no-click' : ''}`}
              onClick={() => hasMainFeatures && handleNavItemClick(() => setActiveScreen('main'))}
            >
              <span className="menu-icon">🏠</span>
              <span className={!hasMainFeatures ? 'disabled' : ''}>{t('menu.home', 'Home')}</span>
            </li>
            {hasCoursePrepFeature && (
              <li
                className={activeScreen === 'course-prep' ? 'active' : ''}
                onClick={() => handleNavItemClick(() => setActiveScreen('course-prep'))}
              >
                <span className="menu-icon">📚</span>
                <span>{t('coursePrep.title', 'Course Preparation')}</span>
              </li>
            )}
            <li
              className={`${activeScreen === 'content-search' ? 'active' : ''} ${!hasContentSearchFeatures ? 'no-click' : ''}`}
              onClick={() => hasContentSearchFeatures && handleNavItemClick(() => setActiveScreen('content-search'))}
            >
              <span className="menu-icon">🔍</span>
              <span className={!hasContentSearchFeatures ? 'disabled' : ''}>{t('contentSearch.title', 'Content Search')}</span>
            </li>
            <li
              className={`${activeScreen === 'grading' ? 'active' : ''} ${!hasGradingFeature ? 'no-click' : ''}`}
              onClick={() => hasGradingFeature && handleNavItemClick(() => setActiveScreen('grading'))}
            >
              <span className="menu-icon">📝</span>
              <span className={!hasGradingFeature ? 'disabled' : ''}>{t('grading.title', 'Grading')}</span>
            </li>
            {/* Report and Session history are not here: they open slide-over
                panels rather than navigating, so they are buttons on the header
                bar, next to the audio/video status they belong with. */}
            {/* Electron only: what is not working, prerequisite checks and environment preparation */}
            {hasServiceManager && (
              <li
                className={`nav-menu-tools${activeScreen === 'setup' ? ' active' : ''}`}
                onClick={() => handleNavItemClick(() => setActiveScreen('setup'))}
              >
                <span className="menu-icon">🧰</span>
                <span>{t('setup.title', 'Setup')}</span>
                {setupAttention > 0 && (
                  <span className="nav-menu-badge" title={t('setup.menuBadge', '{{count}} item needs fixing', { count: setupAttention })}>
                    {setupAttention}
                  </span>
                )}
              </li>
            )}
            {/* Electron only: schema-guarded editor for config.yaml and friends */}
            {hasServiceManager && (
              <li
                className={activeScreen === 'config' ? 'active' : ''}
                onClick={() => handleNavItemClick(() => setActiveScreen('config'))}
              >
                <span className="menu-icon">🔧</span>
                <span>{t('config.title', 'Configuration')}</span>
              </li>
            )}
            {hasServiceManager && (
              <li
                className={activeScreen === 'services' ? 'active' : ''}
                onClick={() => handleNavItemClick(() => setActiveScreen('services'))}
              >
                <span className="menu-icon">🖥️</span>
                <span>{t('services.title', 'Services')}</span>
              </li>
            )}
            {/* Electron only: the native application menu (File/Edit/View/Window) */}
            {isElectron && (
              <li
                className="nav-menu-app-menu"
                onClick={() => {
                  setIsNavMenuOpen(false);
                  openAppMenu();
                }}
              >
                <span className="menu-icon">⚙️</span>
                <span>{t('menu.appMenu', 'Application menu')}</span>
              </li>
            )}
          </ul>
        </div>
      )}
    </div>
  );

  if (activeScreen === 'course-prep') {
    return (
      <header className="top-panel">
        <div className="brand-slot">
          {renderNavMenu()}
          <img src={BrandSlot} alt="Intel Logo" className="logo" />
          <span className="app-title">{t('coursePrep.title', 'Course Preparation')}</span>
        </div>
        <div className="action-slot">
          <LanguageSwitcher />
        </div>
      </header>
    );
  }

  if (activeScreen === 'grading') {
    return (
      <header className="top-panel">
        <div className="brand-slot">
          {renderNavMenu()}
          <img src={BrandSlot} alt="Intel Logo" className="logo" />
          <span className="app-title">{t('grading.title', 'Grading')}</span>
        </div>
        <div className="action-slot">
          <LanguageSwitcher />
        </div>
      </header>
    );
  }

  if (activeScreen === 'content-search') {
    return (
      <header className="top-panel">
        <div className="brand-slot">
          {renderNavMenu()}
          <img src={BrandSlot} alt="Intel Logo" className="logo" />
          <span className="app-title">{t('contentSearch.title', 'Content Search')}</span>
        </div>
        <div className="action-slot">
          <LanguageSwitcher />
        </div>
      </header>
    );
  }

  return (
    <header className="top-panel">
      <div className="brand-slot">
        {renderNavMenu()}
        <img src={BrandSlot} alt="Intel Logo" className="logo" />
        <span className="app-title">{t('header.title')}</span>
      </div>
      <div className="action-slot">
        <LanguageSwitcher />
      </div>
    </header>
  );
};

export default TopPanel;
