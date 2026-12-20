import React, { useState, useEffect, useRef } from 'react';
import logoImg from '../assets/logo.png';
import { API_BASE_URL } from '../config';
import globalAudioManager from '../globalAudioManager';
import './Sidebar.css';

const DAILY_GOAL_MINUTES = 20;

const Sidebar = ({
  currentView,
  onNavigate,
  user,
  onLogout,
  isAdmin,
  subscription,
  onOpenPaywall,
  onOpenNBack,
  onOpenBreathing,
  onOpenPhonemic,
  onOpenSemantic
}) => {
  const [isCollapsed, setIsCollapsed] = useState(() => {
    try {
      const stored = localStorage.getItem('buddy_sidebar_collapsed');
      return stored ? JSON.parse(stored) : false;
    } catch (e) {
      return false;
    }
  });
  const [isHovered, setIsHovered] = useState(false);
  const [ignoreHover, setIgnoreHover] = useState(false);
  const enterTimeoutRef = useRef(null);
  const leaveTimeoutRef = useRef(null);

  const [gtkSubmenuOpen, setGtkSubmenuOpen] = useState(true);
  const [gtkGamesOpen, setGtkGamesOpen] = useState(true);

  const showFull = !isCollapsed || isHovered;
  const isFloatingOverlay = isCollapsed && isHovered;

  const clearHoverTimers = () => {
    if (enterTimeoutRef.current) {
      clearTimeout(enterTimeoutRef.current);
      enterTimeoutRef.current = null;
    }
    if (leaveTimeoutRef.current) {
      clearTimeout(leaveTimeoutRef.current);
      leaveTimeoutRef.current = null;
    }
  };

  useEffect(() => {
    return () => clearHoverTimers();
  }, []);

  const handleMouseEnter = () => {
    if (leaveTimeoutRef.current) {
      clearTimeout(leaveTimeoutRef.current);
      leaveTimeoutRef.current = null;
    }
    if (isCollapsed && !ignoreHover && !isHovered) {
      enterTimeoutRef.current = setTimeout(() => {
        setIsHovered(true);
      }, 60);
    }
  };

  const handleMouseLeave = () => {
    if (enterTimeoutRef.current) {
      clearTimeout(enterTimeoutRef.current);
      enterTimeoutRef.current = null;
    }
    if (isCollapsed) {
      leaveTimeoutRef.current = setTimeout(() => {
        setIsHovered(false);
        setIgnoreHover(false);
      }, 80);
    } else {
      setIgnoreHover(false);
    }
  };

  const handleToggleCollapse = () => {
    clearHoverTimers();
    setIsCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('buddy_sidebar_collapsed', JSON.stringify(next));
      } catch (e) {}
      if (next) {
        setIsHovered(false);
        setIgnoreHover(true);
      } else {
        setIgnoreHover(false);
      }
      return next;
    });
  };

  const getTodayStr = () => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  };

  const todayStr = getTodayStr();
  const storageKey = `speakling_practice_${user?.email || 'guest'}_${todayStr}`;

  const isEffectiveAdmin = Boolean(
    isAdmin ||
      subscription?.is_admin ||
      (user?.email &&
        (user.email.includes('przemek') ||
          user.email.includes('przemyslaw') ||
          user.email.includes('przemokoduje')))
  );

  const [adminTickingInfo, setAdminTickingInfo] = useState({
    isTicking: true,
    status: 'active',
    reason: 'Aktywne liczenie co 1s'
  });

  const [practiceSeconds, setPracticeSeconds] = useState(() => {
    try {
      const val = localStorage.getItem(storageKey);
      return val ? parseInt(val, 10) || 0 : 0;
    } catch (e) {
      return 0;
    }
  });

  const lastActivityRef = useRef(Date.now());
  const practiceSecondsRef = useRef(practiceSeconds);
  practiceSecondsRef.current = practiceSeconds;

  // Inicjalizacja i pobranie zapisanego czasu z backendu
  useEffect(() => {
    if (!user?.token) return;

    fetch(`${API_BASE_URL}/api/user/daily-practice`, {
      headers: {
        'X-Session-Token': user.token
      }
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && data.date === todayStr) {
          const serverSec = parseInt(data.seconds, 10) || 0;
          setPracticeSeconds((prev) => {
            const chosen = Math.max(prev, serverSec);
            try {
              localStorage.setItem(storageKey, String(chosen));
            } catch (e) {}
            return chosen;
          });
        }
      })
      .catch(() => {});
  }, [user?.token, todayStr, storageKey]);

  // Śledzenie aktywnego czasu spędzonego na ćwiczeniach
  useEffect(() => {
    const markActivity = () => {
      lastActivityRef.current = Date.now();
    };

    const isLearningMediaActive = () => {
      if (window.__speakling_is_media_playing || document.body?.dataset?.mediaPlaying === 'true') {
        return true;
      }
      if (window.__speakling_is_reading_aloud) {
        return true;
      }
      if (window.__speakling_live_chat_active) {
        return true;
      }
      if (window.__speakling_reader_chat_active) {
        return true;
      }
      if (globalAudioManager && typeof globalAudioManager.isPlaying === 'function' && globalAudioManager.isPlaying()) {
        return true;
      }
      if (typeof window !== 'undefined' && window.__speakling_global_audio?.isPlaying?.()) {
        return true;
      }
      if (typeof window !== 'undefined' && window.speechSynthesis && window.speechSynthesis.speaking) {
        return true;
      }
      const mediaList = document.querySelectorAll('audio, video');
      for (const m of mediaList) {
        if (!m.paused && !m.ended && m.currentTime > 0) return true;
      }
      return false;
    };

    const handleVisibility = () => {
      if (!document.hidden) markActivity();
    };

    window.addEventListener('mousemove', markActivity, { passive: true });
    window.addEventListener('pointermove', markActivity, { passive: true });
    window.addEventListener('pointerdown', markActivity, { passive: true });
    window.addEventListener('keydown', markActivity, { passive: true });
    window.addEventListener('click', markActivity, { passive: true });
    window.addEventListener('touchstart', markActivity, { passive: true });
    window.addEventListener('touchmove', markActivity, { passive: true });
    window.addEventListener('wheel', markActivity, { passive: true });
    window.addEventListener('focus', markActivity, { passive: true });
    window.addEventListener('speakling-user-active', markActivity, { passive: true });
    document.addEventListener('selectionchange', markActivity, { passive: true });
    document.addEventListener('scroll', markActivity, { capture: true, passive: true });
    document.addEventListener('visibilitychange', handleVisibility, { passive: true });

    let tickCounter = 0;
    const interval = setInterval(() => {
      const isHidden = document.hidden;
      const secSinceLastAction = Math.floor((Date.now() - lastActivityRef.current) / 1000);
      const isMediaPlaying = isLearningMediaActive();

      const isStudyView = ['workspace', 'media', 'notebook', 'stories', 'subtitle-studio', 'dashboard'].includes(
        currentView
      );
      const hasActiveStory = Boolean(
        window.__speakling_has_active_reading ||
          document.querySelector(
            '.story-reading-card, .reader-container, .workspace-story-box, .story-card, .workspace-container'
          )
      );
      const currentInactivityThreshold = hasActiveStory ? 180 : isStudyView ? 120 : 45;
      const hasRecentInteraction = secSinceLastAction <= currentInactivityThreshold;

      if (isEffectiveAdmin) {
        if (isHidden && !isMediaPlaying) {
          setAdminTickingInfo({
            isTicking: false,
            status: 'hidden',
            reason: 'Wstrzymano (karta w tle)'
          });
        } else if (isMediaPlaying) {
          setAdminTickingInfo({
            isTicking: true,
            status: 'media',
            reason: isHidden ? 'Naliczanie: słuchanie w tle' : 'Naliczanie: lektor / audio / wideo'
          });
        } else if (hasRecentInteraction) {
          setAdminTickingInfo({
            isTicking: true,
            status: 'active',
            reason: hasActiveStory
              ? `Naliczanie: czytanie (${secSinceLastAction}s / max ${currentInactivityThreshold}s)`
              : `Naliczanie: aktywność (${secSinceLastAction}s / max ${currentInactivityThreshold}s)`
          });
        } else {
          setAdminTickingInfo({
            isTicking: false,
            status: 'idle',
            reason: `Wstrzymano: brak aktywności (${secSinceLastAction}s > ${currentInactivityThreshold}s)`
          });
        }
      }

      if (isHidden && !isMediaPlaying) return;
      if (!hasRecentInteraction && !isMediaPlaying) return;

      setPracticeSeconds((prev) => {
        const next = prev + 1;
        tickCounter++;

        if (tickCounter % 10 === 0) {
          try {
            localStorage.setItem(storageKey, String(next));
          } catch (e) {}
        }

        if ((tickCounter % 30 === 0 || next % 60 === 0) && user?.token) {
          fetch(`${API_BASE_URL}/api/user/daily-practice`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-Session-Token': user.token
            },
            body: JSON.stringify({
              seconds: next,
              target_minutes: DAILY_GOAL_MINUTES
            })
          }).catch(() => {});
        }

        return next;
      });
    }, 1000);

    return () => {
      clearInterval(interval);
      window.removeEventListener('mousemove', markActivity);
      window.removeEventListener('pointermove', markActivity);
      window.removeEventListener('pointerdown', markActivity);
      window.removeEventListener('keydown', markActivity);
      window.removeEventListener('click', markActivity);
      window.removeEventListener('touchstart', markActivity);
      window.removeEventListener('touchmove', markActivity);
      window.removeEventListener('wheel', markActivity);
      window.removeEventListener('focus', markActivity);
      window.removeEventListener('speakling-user-active', markActivity);
      document.removeEventListener('selectionchange', markActivity);
      document.removeEventListener('scroll', markActivity, { capture: true });
      document.removeEventListener('visibilitychange', handleVisibility);

      try {
        localStorage.setItem(storageKey, String(practiceSecondsRef.current));
      } catch (e) {}
    };
  }, [user?.token, storageKey, isEffectiveAdmin, currentView]);

  const fullPracticeMinutes = Math.floor(practiceSeconds / 60);
  const practicePercentage = Math.min(100, Math.round((fullPracticeMinutes / DAILY_GOAL_MINUTES) * 100));

  let practiceMetaText = `${fullPracticeMinutes} of ${DAILY_GOAL_MINUTES} minutes today`;
  if (fullPracticeMinutes >= DAILY_GOAL_MINUTES) {
    practiceMetaText = `${fullPracticeMinutes} of ${DAILY_GOAL_MINUTES} minutes today · Goal completed`;
  }

  const menuItems = [
    {
      id: 'dashboard',
      label: 'Chat Live',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z" />
          <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
          <line x1="12" y1="19" x2="12" y2="23" />
          <line x1="8" y1="23" x2="16" y2="23" />
        </svg>
      )
    },
    {
      id: 'workspace',
      label: 'Workspace',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z" />
          <path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z" />
        </svg>
      )
    },
    {
      id: 'stories',
      label: 'Saved Stories',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z" />
        </svg>
      )
    },
    {
      id: 'notebook',
      label: 'My Vocabulary',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <path d="M5 8l6 6M4 14l6-6 2 3M2 5h12M9 2v3M22 22l-5-10-5 10M14 18h6" />
        </svg>
      )
    },
    {
      id: 'media',
      label: 'Media Buddy',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="10" />
          <polygon points="10 8 16 12 10 16 10 8" />
        </svg>
      )
    },
    {
      id: 'good-to-know',
      label: 'Good to Know',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <path d="M9 18h6" />
          <path d="M10 22h4" />
          <path d="M15.09 14c.18-.98.65-1.74 1.41-2.5A4.65 4.65 0 0 0 18 8 6 6 0 0 0 6 8c0 1.55.59 2.97 1.5 4 .76.76 1.23 1.52 1.41 2.5h6.18z" />
        </svg>
      )
    }
  ];

  if (isAdmin) {
    menuItems.push({
      id: 'admin',
      label: 'Admin Dashboard',
      icon: (
        <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="23 6 13.5 15.5 8.5 10.5 1 18" />
          <polyline points="17 6 23 6 23 12" />
        </svg>
      )
    });
  }

  const handleItemClick = (item) => {
    if (item.disabled) return;
    if (item.id === 'good-to-know') {
      if (currentView === 'good-to-know') {
        setGtkSubmenuOpen((prev) => !prev);
      } else {
        setGtkSubmenuOpen(true);
      }
    }
    onNavigate(item.id);
  };

  const labelAnimClass = showFull ? 'sidebar-label-open' : 'sidebar-label-closed';
  const springAnimClass = showFull ? 'sidebar-spring-open' : 'sidebar-spring-close';

  return (
    <div
      className={`sidebar-spacer ${
        isCollapsed ? 'is-collapsed sidebar-spring-close' : 'is-expanded sidebar-spring-open'
      }`}
    >
      <aside
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        className={`mission-sidebar ${springAnimClass} ${showFull ? 'is-open' : 'collapsed'} ${
          isFloatingOverlay ? 'is-floating' : ''
        }`}
      >
        {/* Header / Logo — kliknięcie zwija lub przypina menu (identycznie jak KeepGoals i AgentOS) */}
        <div className="sidebar-brand-wrap">
          <button
            type="button"
            className="sidebar-brand-btn"
            onClick={handleToggleCollapse}
            title={isCollapsed ? 'Przypnij rozwinięte menu' : 'Zwiń menu'}
            aria-label={isCollapsed ? 'Rozwiń menu' : 'Zwiń menu'}
          >
            <span className="sidebar-icon-slot">
              <img src={logoImg} alt="Speakling" className="brand-logo-img" />
            </span>
            <span className={`brand-name-unified ${labelAnimClass}`}>speakling</span>
          </button>
        </div>

        {/* Menu Nawigacyjne — stała kolumna ikon 44px = idealne kółko przy zwiniętym 72px */}
        <nav className="sidebar-nav" aria-label="Nawigacja Speakling">
          {menuItems.map((item) => (
            <React.Fragment key={item.id}>
              <button
                type="button"
                className={`nav-item nav-item-${item.id} ${currentView === item.id ? 'active' : ''} ${
                  item.disabled ? 'disabled' : ''
                }`}
                onClick={() => handleItemClick(item)}
                disabled={item.disabled}
                title={item.disabled ? `${item.label} (Wkrótce / Coming Soon)` : !showFull ? item.label : undefined}
              >
                <span className="sidebar-icon-slot nav-icon">{item.icon}</span>
                <span className={`nav-label-wrap ${labelAnimClass}`}>
                  <span className="nav-label">{item.label}</span>
                  {item.id === 'good-to-know' && (
                    <span
                      className={`nav-submenu-chevron ${gtkSubmenuOpen ? 'open' : ''}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        setGtkSubmenuOpen((prev) => !prev);
                      }}
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                        <polyline points="6 9 12 15 18 9" />
                      </svg>
                    </span>
                  )}
                  {item.badge && <span className="nav-badge-pill">{item.badge}</span>}
                </span>
              </button>

              {item.id === 'good-to-know' && (
                <div className={`sidebar-submenu-collapse ${gtkSubmenuOpen && showFull ? 'is-visible' : ''}`}>
                  <div className="sidebar-submenu">
                    <button
                      type="button"
                      className="sidebar-submenu-item"
                      onClick={() => {
                        if (onOpenBreathing) onOpenBreathing();
                      }}
                    >
                      <span className="submenu-icon">
                        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                          <circle cx="12" cy="12" r="10" />
                          <polyline points="12 6 12 12 16 14" />
                        </svg>
                      </span>
                      <span className="submenu-label">Oddech 4-7-8</span>
                      <span className="submenu-pill">RELAKS</span>
                    </button>

                    <button
                      type="button"
                      className={`sidebar-submenu-item sidebar-submenu-group-btn ${gtkGamesOpen ? 'open' : ''}`}
                      onClick={() => setGtkGamesOpen((prev) => !prev)}
                    >
                      <span className="submenu-icon">
                        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                          <rect x="3" y="3" width="7" height="7" rx="1" />
                          <rect x="14" y="3" width="7" height="7" rx="1" />
                          <rect x="14" y="14" width="7" height="7" rx="1" />
                          <rect x="3" y="14" width="7" height="7" rx="1" />
                        </svg>
                      </span>
                      <span className="submenu-label">Gry</span>
                      <span className={`nav-submenu-chevron ${gtkGamesOpen ? 'open' : ''}`}>
                        <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                          <polyline points="6 9 12 15 18 9" />
                        </svg>
                      </span>
                    </button>

                    {gtkGamesOpen && (
                      <div className="sidebar-nested-games">
                        <button
                          type="button"
                          className="sidebar-submenu-item nested-game-item"
                          onClick={() => {
                            if (onOpenNBack) onOpenNBack();
                          }}
                        >
                          <span className="submenu-dot" />
                          <span className="submenu-label">Dual N-Back</span>
                        </button>

                        <button
                          type="button"
                          className="sidebar-submenu-item nested-game-item"
                          onClick={() => {
                            if (onOpenPhonemic) onOpenPhonemic();
                          }}
                        >
                          <span className="submenu-dot" />
                          <span className="submenu-label">Płynność fonemiczna</span>
                        </button>

                        <button
                          type="button"
                          className="sidebar-submenu-item nested-game-item"
                          onClick={() => {
                            if (onOpenSemantic) onOpenSemantic();
                          }}
                        >
                          <span className="submenu-dot" />
                          <span className="submenu-label">Płynność semantyczna</span>
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </React.Fragment>
          ))}
        </nav>

        {/* Stopka: Daily Practice + Help & Feedback + przemokoduje.com + Email + Wyloguj */}
        <div className="sidebar-footer">
          <div className={`daily-practice-collapse ${showFull ? 'is-visible' : ''}`}>
            <div className={`daily-practice-card ${isEffectiveAdmin ? 'admin-mode-card' : ''}`}>
              <div className="practice-card-header">
                <span className="practice-card-title">Your daily practice</span>
                {isEffectiveAdmin && (
                  <span
                    className="admin-practice-badge"
                    title="Dokładny podgląd co do sekundy w trybie administratora"
                  >
                    ADMIN
                  </span>
                )}
              </div>

              {isEffectiveAdmin ? (
                <div className="admin-practice-timer-box">
                  <div className="admin-timer-row">
                    <span className="admin-timer-digits">
                      {String(Math.floor(practiceSeconds / 60)).padStart(2, '0')}:
                      {String(practiceSeconds % 60).padStart(2, '0')}
                    </span>
                    <span className="admin-timer-goal">
                      / {DAILY_GOAL_MINUTES}:00 ({practiceSeconds}s)
                    </span>
                    <span className="admin-timer-pct">
                      {Math.min(100, (practiceSeconds / (DAILY_GOAL_MINUTES * 60)) * 100).toFixed(1)}%
                    </span>
                  </div>
                  <div className={`admin-timer-status ${adminTickingInfo.isTicking ? 'ticking' : 'paused'}`}>
                    <span className="admin-timer-dot" />
                    <span className="admin-timer-reason">{adminTickingInfo.reason}</span>
                  </div>
                </div>
              ) : (
                <p className="practice-card-sub">
                  {practicePercentage >= 100 ? 'Great job! Daily goal achieved.' : 'A little English, every day.'}
                </p>
              )}

              <div className="practice-progress-bar">
                <div
                  className="practice-progress-fill"
                  style={{
                    width: `${Math.max(
                      practiceSeconds > 0 ? 3 : 0,
                      isEffectiveAdmin
                        ? Math.min(100, (practiceSeconds / (DAILY_GOAL_MINUTES * 60)) * 100)
                        : practicePercentage
                    )}%`
                  }}
                />
              </div>

              <span className="practice-card-meta">
                {isEffectiveAdmin ? (
                  <>
                    {fullPracticeMinutes} z {DAILY_GOAL_MINUTES} min · do +1 min: {60 - (practiceSeconds % 60)}s
                  </>
                ) : (
                  practiceMetaText
                )}
              </span>
            </div>
          </div>

          <div className="sidebar-footer-rows">
            <button
              type="button"
              className={`sidebar-footer-link ${currentView === 'help-feedback' ? 'active' : ''}`}
              onClick={() => onNavigate('help-feedback')}
              title="Help & feedback"
            >
              <span className="sidebar-icon-slot-sm">
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="10" />
                  <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
                  <line x1="12" y1="17" x2="12.01" y2="17" />
                </svg>
              </span>
              <span className={`sidebar-footer-text ${labelAnimClass}`}>Help &amp; feedback</span>
            </button>

            <a
              href="https://przemokoduje.com"
              target="_blank"
              rel="noopener noreferrer"
              className="sidebar-footer-link"
              title="Przejdź do przemokoduje.com"
            >
              <span className="sidebar-icon-slot-sm">
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="10" />
                  <line x1="2" y1="12" x2="22" y2="12" />
                  <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
                </svg>
              </span>
              <span className={`sidebar-footer-text ${labelAnimClass}`}>przemokoduje.com</span>
            </a>

            {user && (
              <div className="sidebar-footer-user" title={user.email || ''}>
                <span className="sidebar-icon-slot-xs">
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                    <circle cx="12" cy="12" r="10" />
                    <circle cx="12" cy="10" r="3" />
                    <path d="M7 20.662V19a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v1.662" />
                  </svg>
                </span>
                <span className={`sidebar-footer-text ${labelAnimClass}`}>{user.email}</span>
              </div>
            )}

            {user && (
              <button
                type="button"
                className="sidebar-logout-pill"
                onClick={onLogout}
                title="Wyloguj się"
              >
                <span className="sidebar-icon-slot-pill">
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                    <polyline points="16 17 21 12 16 7" />
                    <line x1="21" y1="12" x2="9" y2="12" />
                  </svg>
                </span>
                <span className={`sidebar-logout-text ${labelAnimClass}`}>Wyloguj się</span>
              </button>
            )}
          </div>
        </div>
      </aside>
    </div>
  );
};

export default Sidebar;
