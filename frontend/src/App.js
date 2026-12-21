import React, { useState, useEffect, useCallback } from 'react';
import './App.css';
import Sidebar from './components/Sidebar';
import TopBar from './components/TopBar';
import Dashboard from './components/Dashboard';
import Workspace from './components/Workspace';
import SavedStories from './components/Story/SavedStories';
import Auth from './components/Auth/Auth';
import VocabularyView from './components/Vocabulary/VocabularyView';
import VocabularyDrawer from './components/Vocabulary/VocabularyDrawer';
import TranslatorDrawer from './components/Translator/TranslatorDrawer';
import MediaBuddy from './components/Media/MediaBuddy';
import Flashcards from './components/Flashcards';
import { API_BASE_URL } from './config';
import AdminDashboard from './components/Admin/AdminDashboard';
import GoodToKnow, { DualNBackModal, BreathingModal, PhonemicFluencyModal, SemanticFluencyModal } from './components/GoodToKnow';
import HelpFeedback from './components/Help/HelpFeedback';
import PaywallModal from './components/Paywall/PaywallModal';
import { HintsProvider, ShortcutsModal } from './features/hints';
import CookieNotice from './components/CookieNotice';
import { trackEvent, trackPageView } from './utils/analytics';
import { signOut as firebaseSignOut } from 'firebase/auth';
import { firebaseAuth } from './config/firebase';

const DEFAULT_GUEST_SUBSCRIPTION = {
  tier: 'starter',
  status: 'free',
  name: 'Tryb podglądu (Demo)',
  can_access_mastery: false,
  can_access_media: false,
  can_access_industry_modes: false,
  can_buy_topup: false,
  minutes_remaining: 5.0,
  live_minutes_limit: 5.0,
  is_admin: false,
};

function createLocalGuestUser() {
  try {
    const cached = localStorage.getItem('buddy_guest_user');
    if (cached) {
      const parsed = JSON.parse(cached);
      if (parsed && parsed.is_guest) return parsed;
    }
  } catch (e) {}
  return {
    email: 'guest@demo.speakling.ai',
    name: 'Gość (Demo)',
    full_name: 'Gość (Demo)',
    is_guest: true,
    token: '',
    subscription: DEFAULT_GUEST_SUBSCRIPTION,
  };
}

function App() {
  const [currentView, setCurrentView] = useState(() => {
    const savedView = localStorage.getItem("buddy_current_view");
    if (savedView && savedView !== 'dashboard') return savedView;
    return 'workspace';
  });
  const [user, setUser] = useState(() => {
    const stored = localStorage.getItem("buddy_user");
    return stored ? JSON.parse(stored) : createLocalGuestUser();
  });
  const [showAuthScreen, setShowAuthScreen] = useState(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      return params.get('auth') === '1' || params.get('login') === '1';
    } catch (e) {
      return false;
    }
  });
  const [authPromptMessage, setAuthPromptMessage] = useState("");

  const [isAdmin, setIsAdmin] = useState(false);
  const [selectedVoice, setSelectedVoice] = useState(() => {
    return localStorage.getItem("buddy_selected_voice") || "en-US-BrianNeural";
  });

  const handleVoiceChange = (newVoice) => {
    if (!newVoice) return;
    setSelectedVoice(newVoice);
    localStorage.setItem("buddy_selected_voice", newVoice);
  };

  const [subscription, setSubscription] = useState(() => {
    return user?.subscription || null;
  });
  const [paywallOpen, setPaywallOpen] = useState(false);
  const [paywallReason, setPaywallReason] = useState(null);
  const [nBackModalOpen, setNBackModalOpen] = useState(false);
  const [breathingModalOpen, setBreathingModalOpen] = useState(false);
  const [phonemicModalOpen, setPhonemicModalOpen] = useState(false);
  const [semanticModalOpen, setSemanticModalOpen] = useState(false);

  const openAuthScreen = (message = "") => {
    setAuthPromptMessage(message);
    setShowAuthScreen(true);
  };

  const openPaywall = (reason = null) => {
    trackEvent("paywall_open", {
      reason: typeof reason === "string" ? reason : (reason?.feature || "manual"),
      is_guest: Boolean(user?.is_guest),
    });
    if (user?.is_guest) {
      const msg =
        reason?.feature === 'media_custom_video'
          ? "Załóż darmowe konto lub zaloguj się, aby dodawać własne filmy z YouTube."
          : reason?.feature === 'live_quota'
            ? "Wykorzystałeś 5-minutowy limit rozmowy Live w trybie gościa. Zaloguj się, aby kontynuować."
            : "Załóż darmowe konto lub zaloguj się, aby zapisać postępy i odblokować pełne funkcje Speakling.";
      openAuthScreen(msg);
      return;
    }
    setPaywallReason(reason);
    setPaywallOpen(true);
  };

  // Pomiar odsłon SPA (GTM dataLayer) przy każdej zmianie widoku / ekranu logowania
  useEffect(() => {
    const viewName = showAuthScreen ? "auth" : (currentView || "workspace");
    trackPageView(`/speakling/${viewName}`, `Speakling — ${viewName}`);
  }, [currentView, showAuthScreen]);

  // Automatyczna inicjalizacja sesji gościa na backendzie (5 min Live AI + TTS bez logowania)
  useEffect(() => {
    if (!user?.is_guest) return;
    trackEvent("guest_mode_start", { view: currentView || "workspace" });
    let cancelled = false;
    fetch(`${API_BASE_URL}/api/auth/guest`, { method: 'POST' })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (cancelled || !data || !data.token) return;
        const guestUser = {
          ...data,
          name: data.name || data.full_name || 'Gość (Demo)',
          is_guest: true,
        };
        try {
          localStorage.setItem('buddy_guest_user', JSON.stringify(guestUser));
        } catch (e) {}
        setUser((prev) => (prev && !prev.is_guest ? prev : guestUser));
        if (data.subscription) {
          setSubscription(data.subscription);
        }
      })
      .catch((err) => console.warn('Guest session init failed:', err));
    return () => {
      cancelled = true;
    };
  }, [user?.is_guest]);

  const userToken = user?.token;

  const fetchSubscription = useCallback(async () => {
    if (!userToken) return;
    try {
      const res = await fetch(`${API_BASE_URL}/api/subscription/status`, {
        headers: { "X-Session-Token": userToken }
      });
      if (res.ok) {
        const data = await res.json();
        setSubscription(data.subscription);
        if (data.subscription?.is_admin) {
          setIsAdmin(true);
          setUser(prev => {
            if (!prev || prev.is_admin === true) return prev;
            const updated = { ...prev, is_admin: true };
            try { localStorage.setItem("buddy_user", JSON.stringify(updated)); } catch (e) {}
            return updated;
          });
        }
      } else {
        setSubscription(prev => prev || {
          tier: 'starter',
          status: 'free',
          name: 'Starter (Free)',
          can_access_mastery: false,
          can_access_media: false,
          can_access_industry_modes: false,
          can_buy_topup: false,
          minutes_remaining: 5.0,
          live_minutes_limit: 5.0,
          is_admin: false
        });
      }
    } catch (e) {
      console.warn("Błąd pobierania subskrypcji:", e);
      setSubscription(prev => prev || {
        tier: 'starter',
        status: 'free',
        name: 'Starter (Free)',
        can_access_mastery: false,
        can_access_media: false,
        can_access_industry_modes: false,
        can_buy_topup: false,
        minutes_remaining: 5.0,
        live_minutes_limit: 5.0,
        is_admin: false
      });
    }
  }, [userToken]);

  useEffect(() => {
    if (userToken) {
      fetchSubscription();
      fetch(`${API_BASE_URL}/api/admin/verify`, {
        headers: { "X-Session-Token": userToken }
      })
      .then(res => {
        if (res.ok) {
          setIsAdmin(true);
          setUser(prev => {
            if (!prev || prev.is_admin === true) return prev;
            const updated = { ...prev, is_admin: true };
            try { localStorage.setItem("buddy_user", JSON.stringify(updated)); } catch (e) {}
            return updated;
          });
        } else {
          setIsAdmin(false);
        }
      })
      .catch(() => setIsAdmin(false));
    } else {
      setIsAdmin(false);
      setSubscription(null);
    }
  }, [userToken, fetchSubscription]);

  const [generatedText, setGeneratedText] = useState(() => {
    return localStorage.getItem("buddy_generated_text") || "";
  });
  const [currentStoryTitle, setCurrentStoryTitle] = useState(() => {
    return localStorage.getItem("buddy_current_story_title") || "";
  });
  const [currentStoryId, setCurrentStoryId] = useState(() => {
    const id = localStorage.getItem("buddy_current_story_id");
    return id ? JSON.parse(id) : null;
  });

  useEffect(() => {
    localStorage.setItem("buddy_generated_text", generatedText);
  }, [generatedText]);

  useEffect(() => {
    localStorage.setItem("buddy_current_story_title", currentStoryTitle);
  }, [currentStoryTitle]);

  useEffect(() => {
    if (currentStoryId !== null) {
      localStorage.setItem("buddy_current_story_id", JSON.stringify(currentStoryId));
    } else {
      localStorage.removeItem("buddy_current_story_id");
    }
  }, [currentStoryId]);

  const [externalFlashcardsWords, setExternalFlashcardsWords] = useState([]);

  const [customAlert, setCustomAlert] = useState(null);

  useEffect(() => {
    const originalAlert = window.alert;
    window.alert = (message) => {
      setCustomAlert(message);
    };
    return () => {
      window.alert = originalAlert;
    };
  }, []);

  // Dynamiczne wykrywanie urządzeń mobilnych oraz zmniejszenia ekranu i przekierowanie na wersję mobilną
  useEffect(() => {
    let resizeTimer = null;
    let isRedirecting = false;

    const checkMobileRedirect = () => {
      if (isRedirecting) return;
      const isPhoneDevice = /Mobi|Android.*Mobile|iPhone|iPod/i.test(navigator.userAgent) || 
                            (window.screen && Math.min(window.screen.width, window.screen.height) <= 500);
      const isMobileViewport = window.innerWidth < 768;

      if (isPhoneDevice || isMobileViewport) {
        const path = window.location.pathname;
        if (!path.startsWith('/speakling/mobile') && !path.startsWith('/speakling/mobile/')) {
          isRedirecting = true;
          const searchParams = new URLSearchParams(window.location.search);
          searchParams.delete('cb');
          searchParams.set('cb', String(Date.now()));
          const query = searchParams.toString();
          const target = window.location.origin + '/speakling/mobile/?' + query + window.location.hash;
          window.location.replace(target);
        }
      }
    };

    checkMobileRedirect();

    const handleResize = () => {
      clearTimeout(resizeTimer);
      if (window.innerWidth < 768) {
        resizeTimer = setTimeout(checkMobileRedirect, 80);
      }
    };

    window.addEventListener('resize', handleResize);
    
    return () => {
      clearTimeout(resizeTimer);
      window.removeEventListener('resize', handleResize);
    };
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const playFlashcards = params.get('play_flashcards') === 'true';
    const wordsB64 = params.get('words');
    if (playFlashcards && wordsB64) {
      try {
        const decoded = decodeURIComponent(escape(window.atob(wordsB64)));
        const parsedWords = JSON.parse(decoded);
        if (Array.isArray(parsedWords) && parsedWords.length > 0) {
          setExternalFlashcardsWords(parsedWords);
        }
      } catch (e) {
        console.error("Failed to parse external flashcards words from URL:", e);
      }
      
      // Clean query parameters from URL without reloading
      const url = new URL(window.location);
      url.searchParams.delete('play_flashcards');
      url.searchParams.delete('words');
      window.history.replaceState({}, document.title, url.pathname + url.search);
    }
  }, []);

  // Obsługa powrotu z bramki Stripe (Stripe Checkout)
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const payment = params.get('payment');
    const sessionId = params.get('session_id');

    if (payment === 'success') {
      trackEvent("purchase", { provider: "stripe", session_id: sessionId || "" });
      if (sessionId && user?.token) {
        fetch(`${API_BASE_URL}/api/stripe/verify-session`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-Session-Token': user.token
          },
          body: JSON.stringify({ session_id: sessionId })
        })
        .then(res => res.json())
        .then(data => {
          if (data.subscription) {
            setSubscription(data.subscription);
          }
          setCustomAlert("Dziękujemy! Twój pakiet został pomyślnie zaktualizowany. Ciesz się pełnymi możliwościami Speakling!");
        })
        .catch(err => {
          console.error("Błąd weryfikacji sesji Stripe:", err);
          fetchSubscription();
        });
      } else {
        setCustomAlert("Dziękujemy! Płatność przebiegła pomyślnie.");
        fetchSubscription();
      }

      const url = new URL(window.location);
      url.searchParams.delete('payment');
      url.searchParams.delete('session_id');
      url.searchParams.delete('plan');
      url.searchParams.delete('topup');
      window.history.replaceState({}, document.title, url.pathname + url.search);
    } else if (payment === 'cancelled') {
      setCustomAlert("Płatność została anulowana. Możesz powrócić do wyboru planu w dowolnym momencie.");
      const url = new URL(window.location);
      url.searchParams.delete('payment');
      window.history.replaceState({}, document.title, url.pathname + url.search);
    }
  }, [user]);

  const handleLoginSuccess = (userData) => {
    const authenticatedUser = { ...userData, is_guest: false };
    localStorage.setItem("buddy_user", JSON.stringify(authenticatedUser));
    localStorage.removeItem("buddy_guest_user");
    setUser(authenticatedUser);
    setShowAuthScreen(false);
    setAuthPromptMessage("");
    if (userData.subscription) {
      setSubscription(userData.subscription);
    }
  };

  const handleLogout = async () => {
    try {
      await firebaseSignOut(firebaseAuth);
    } catch (e) {}
    if (user && user.token && !user.is_guest) {
      try {
        await fetch(`${API_BASE_URL}/api/logout`, {
          method: "POST",
          headers: { "X-Session-Token": user.token }
        });
      } catch (e) {
        console.error("Błąd API wylogowania:", e);
      }
    }
    localStorage.removeItem("buddy_user");
    localStorage.removeItem("buddy_current_view");
    localStorage.removeItem("buddy_generated_text");
    localStorage.removeItem("buddy_current_story_title");
    localStorage.removeItem("buddy_current_story_id");
    localStorage.removeItem("buddy_selected_story_id");
    localStorage.removeItem("media_buddy_custom_videos");
    localStorage.removeItem("media_buddy_last_video_id");
    localStorage.removeItem("media_buddy_last_youtube_id");
    localStorage.removeItem("media_buddy_video_progress");
    setUser(createLocalGuestUser());
    setSubscription(DEFAULT_GUEST_SUBSCRIPTION);
    setIsAdmin(false);
    setGeneratedText("");
    setCurrentStoryTitle("");
    setCurrentStoryId(null);
    setShowAuthScreen(true);
  };

  const handleNavigate = (view) => {
    setCurrentView(view);
    localStorage.setItem("buddy_current_view", view);
  };

  const [openLiveSettingsTrigger, setOpenLiveSettingsTrigger] = useState(0);

  const handleOpenLiveSettings = () => {
    if (currentView !== 'dashboard') {
      setCurrentView('dashboard');
      localStorage.setItem("buddy_current_view", 'dashboard');
    }
    setOpenLiveSettingsTrigger(Date.now());
  };

  const getPageTitle = () => {
    switch (currentView) {
      case 'dashboard': return 'Chat Live';
      case 'workspace': return 'Practice Room';
      case 'stories': return 'Saved Stories';
      case 'notebook': return 'My Vocabulary';
      case 'media': return 'Media Buddy';
      case 'admin': return 'Panel Administratora';
      case 'good-to-know': return 'Good to know';
      case 'help-feedback': return 'Help & Feedback';
      default: return 'Speakling';
    }
  };

  if (showAuthScreen || !user) {
    return (
      <>
        <Auth
          onLoginSuccess={handleLoginSuccess}
          onContinueAsGuest={() => {
            setShowAuthScreen(false);
            setAuthPromptMessage("");
          }}
          initialInfoMessage={authPromptMessage}
        />
        <CookieNotice />
      </>
    );
  }

  return (
    <HintsProvider currentView={currentView}>
    <div className="App mission-layout">
      <Sidebar 
        currentView={currentView} 
        onNavigate={handleNavigate} 
        user={user} 
        onLogout={user?.is_guest ? () => openAuthScreen() : handleLogout} 
        isAdmin={isAdmin}
        subscription={subscription}
        onOpenPaywall={openPaywall}
        onOpenNBack={() => setNBackModalOpen(true)}
        onOpenBreathing={() => setBreathingModalOpen(true)}
        onOpenPhonemic={() => setPhonemicModalOpen(true)}
        onOpenSemantic={() => setSemanticModalOpen(true)}
      />
      
      <main className="main-content">
        <TopBar 
          title={getPageTitle()} 
          user={user} 
          subscription={subscription}
          onOpenPaywall={openPaywall}
          onOpenAuth={() => openAuthScreen()}
          selectedVoice={selectedVoice}
          onVoiceChange={handleVoiceChange}
          onOpenLiveSettings={handleOpenLiveSettings}
          onLogout={handleLogout}
        />
        {user?.is_guest && (
          <div
            style={{
              background: "linear-gradient(90deg, #E8F0FE 0%, #F4F6FA 100%)",
              borderBottom: "1px solid #D2E3FC",
              padding: "8px 24px",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: "12px",
              flexWrap: "wrap",
              fontSize: "13px",
              color: "#191C23",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
              <span
                style={{
                  background: "#005BBF",
                  color: "#FFFFFF",
                  fontSize: "11px",
                  fontWeight: 700,
                  padding: "2px 8px",
                  borderRadius: "9999px",
                  letterSpacing: "0.03em",
                }}
              >
                TRYB PODGLĄDU
              </span>
              <span>
                Testujesz Speakling bez logowania: <strong>3 czytanki</strong>, <strong>4 filmy w Media Buddy</strong> oraz{" "}
                <strong>5 min rozmowy Live AI</strong>.
              </span>
            </div>
            <button
              type="button"
              onClick={() => openAuthScreen()}
              style={{
                background: "#005BBF",
                color: "#FFFFFF",
                border: "none",
                borderRadius: "9999px",
                padding: "5px 14px",
                fontSize: "12.5px",
                fontWeight: 600,
                cursor: "pointer",
                whiteSpace: "nowrap",
              }}
            >
              Zaloguj się / Załóż konto →
            </button>
          </div>
        )}
        <div className="view-container">
          {currentView === 'dashboard' ? (
            <Dashboard 
              onNavigateToWorkspace={() => handleNavigate('workspace')} 
              user={user} 
              subscription={subscription}
              onOpenPaywall={openPaywall}
              onSubscriptionUpdated={setSubscription}
              openSettingsTrigger={openLiveSettingsTrigger}
            />
          ) : currentView === 'stories' ? (
            <SavedStories 
              user={user} 
              subscription={subscription}
              onOpenPaywall={openPaywall}
              onSelectStory={(text, title, id) => {
                setGeneratedText(text);
                setCurrentStoryTitle(title);
                setCurrentStoryId(id);
                handleNavigate('workspace');
              }}
              onStartLiveChat={(storyId) => {
                localStorage.setItem("buddy_selected_story_id", storyId);
                handleNavigate('dashboard');
              }}
              onCreateStory={() => {
                setGeneratedText("");
                setCurrentStoryTitle("");
                setCurrentStoryId(null);
                handleNavigate('workspace');
              }}
            />
          ) : currentView === 'notebook' ? (
            <VocabularyView 
              user={user}
              onNavigateToWorkspace={() => handleNavigate('workspace')}
              subscription={subscription}
              onOpenPaywall={openPaywall}
            />
          ) : currentView === 'media' || currentView === 'subtitle-studio' ? (
            <MediaBuddy 
              user={user}
              subscription={subscription}
              onOpenPaywall={openPaywall}
              onNavigate={handleNavigate}
            />
          ) : currentView === 'admin' ? (
            <AdminDashboard 
              user={user}
              subscription={subscription}
              onSubscriptionUpdated={(updatedSub) => setSubscription(updatedSub)}
            />
          ) : currentView === 'help-feedback' ? (
            <HelpFeedback 
              user={user} 
              onNavigate={handleNavigate} 
            />
          ) : currentView === 'good-to-know' ? (
            <GoodToKnow
              onOpenNBack={() => setNBackModalOpen(true)}
              onOpenBreathing={() => setBreathingModalOpen(true)}
              onOpenPhonemic={() => setPhonemicModalOpen(true)}
              onOpenSemantic={() => setSemanticModalOpen(true)}
            />
          ) : (
            <Workspace 
              onNavigateToDashboard={() => handleNavigate('dashboard')} 
              onNavigateToVocabulary={() => handleNavigate('notebook')}
              user={user}
              isAdmin={isAdmin}
              generatedText={generatedText}
              setGeneratedText={setGeneratedText}
              currentStoryTitle={currentStoryTitle}
              setCurrentStoryTitle={setCurrentStoryTitle}
              currentStoryId={currentStoryId}
              setCurrentStoryId={setCurrentStoryId}
              subscription={subscription}
              onOpenPaywall={openPaywall}
              selectedVoice={selectedVoice}
              onVoiceChange={handleVoiceChange}
            />
          )}
        </div>
      </main>

      {/* Pływający wskaźnik trybu symulacji dla administratora */}
      {isAdmin && subscription?.admin_preview_role && subscription?.admin_preview_role !== 'admin' && (
        <div className="admin-floating-simulator-pill animate-fade-in">
          <span className="pill-dot" />
          <span className="pill-label">
            Tryb testowy: <strong>{subscription.admin_preview_role.toUpperCase()}</strong>
          </span>
          <button 
            type="button" 
            className="pill-action-btn"
            onClick={() => handleNavigate('admin')}
          >
            Zmień w panelu
          </button>
          <button 
            type="button" 
            className="pill-action-btn pill-btn-exit"
            onClick={async () => {
              try {
                const res = await fetch(`${API_BASE_URL}/api/admin/set-preview-role`, {
                  method: 'POST',
                  headers: {
                    'Content-Type': 'application/json',
                    'X-Session-Token': user?.token || ''
                  },
                  body: JSON.stringify({ role: 'admin' })
                });
                const data = await res.json();
                if (data.subscription) setSubscription(data.subscription);
              } catch (e) {
                console.error(e);
              }
            }}
          >
            ✕ Wyłącz
          </button>
        </div>
      )}

      {externalFlashcardsWords.length > 0 && (
        <div className="flashcards-fullpage-overlay">
          <div className="flashcards-wrapper-modal glass-panel">
            <Flashcards 
              notebookWords={externalFlashcardsWords} 
              onFinishExercises={() => setExternalFlashcardsWords([])} 
              user={user}
            />
          </div>
        </div>
      )}

      {currentView !== 'notebook' && (
        <>
          <VocabularyDrawer user={user} />
          <TranslatorDrawer user={user} />
        </>
      )}

      {/* Modal Paywalla */}
      <PaywallModal 
        isOpen={paywallOpen}
        onClose={() => setPaywallOpen(false)}
        user={user}
        subscription={subscription}
        initialReason={paywallReason}
        onSubscriptionUpdated={(newSub) => setSubscription(newSub)}
      />

      {/* Modal gry naukowej Dual N-Back */}
      <DualNBackModal
        isOpen={nBackModalOpen}
        onClose={() => setNBackModalOpen(false)}
      />

      {/* Modal ćwiczenia oddechowego 4-7-8 */}
      <BreathingModal
        isOpen={breathingModalOpen}
        onClose={() => setBreathingModalOpen(false)}
      />

      {/* Modal ćwiczenia Płynności fonemicznej */}
      <PhonemicFluencyModal
        isOpen={phonemicModalOpen}
        onClose={() => setPhonemicModalOpen(false)}
      />

      {/* Modal ćwiczenia Płynności semantycznej */}
      <SemanticFluencyModal
        isOpen={semanticModalOpen}
        onClose={() => setSemanticModalOpen(false)}
      />

      {customAlert && (
        <div className="modal-overlay" style={{ zIndex: 10000 }}>
          <div className="modal-content">
            <h3>Notification</h3>
            <p>{customAlert}</p>
            <div className="modal-actions">
              <button onClick={() => setCustomAlert(null)} className="btn-primary">OK</button>
            </div>
          </div>
        </div>
      )}
      {currentView !== 'dashboard' && (
        <button 
          className="live-chat-floating-bubble" 
          onClick={() => handleNavigate('dashboard')}
          title="Chat Live"
        >
          <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
          </svg>
        </button>
      )}
      <ShortcutsModal />
      <CookieNotice />
    </div>
    </HintsProvider>
  );
}

export default App;