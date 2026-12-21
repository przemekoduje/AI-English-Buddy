const APP_NAME = "speakling";
const STORAGE_KEY = "przemokoduje_cookie_consent_v2";
const COOKIE_NAME = "pk_cookie_consent";

export function getSavedConsent() {
  if (typeof window === "undefined") return null;
  try {
    const match = document.cookie.match(/(?:^|;\s*)pk_cookie_consent=(all|essential)/);
    if (match) return match[1];
  } catch (e) {}
  try {
    const ls = window.localStorage && window.localStorage.getItem(STORAGE_KEY);
    if (ls === "all" || ls === "essential") return ls;
  } catch (e) {}
  return null;
}

export function applyCookieConsent(choice) {
  if (typeof window === "undefined") return;
  const normalized = choice === "all" ? "all" : "essential";
  try {
    const isProd = /(^|\.)przemokoduje\.com$/i.test(window.location.hostname);
    let cookieStr = `${COOKIE_NAME}=${normalized}; Path=/; Max-Age=31536000; SameSite=Lax`;
    if (isProd) cookieStr += "; Domain=.przemokoduje.com; Secure";
    document.cookie = cookieStr;
  } catch (e) {}
  try {
    if (window.localStorage) {
      window.localStorage.setItem(STORAGE_KEY, normalized);
    }
  } catch (e) {}
  if (typeof window.gtag === "function") {
    window.gtag("consent", "update", {
      analytics_storage: normalized === "all" ? "granted" : "denied",
      ad_storage: "denied",
      ad_user_data: "denied",
      ad_personalization: "denied",
    });
  }
  trackEvent("cookie_consent_update", { consent_choice: normalized });
}

export function isInternalUser() {
  if (typeof window === "undefined") return true;
  if (window.__PK_INTERNAL_USER__) return true;
  try {
    if (/^(localhost|127\.0\.0\.1)$/i.test(window.location.hostname)) return true;
    if (/(?:^|;\s*)pk_internal_user=1(?:;|$)/.test(document.cookie)) return true;
    if (/(?:^|;\s*)pk_admin_ui=1(?:;|$)/.test(document.cookie)) return true;
    if (window.localStorage && window.localStorage.getItem("przemokoduje_internal_user") === "1") return true;
  } catch (e) {}
  return false;
}

export function trackEvent(eventName, params = {}) {
  if (typeof window === "undefined" || isInternalUser()) return;
  const payload = { app_name: APP_NAME, ...params };
  if (typeof window.gtag === "function") {
    window.gtag("event", eventName, payload);
  }
  window.dataLayer = window.dataLayer || [];
  window.dataLayer.push({
    event: eventName,
    ...payload,
  });
}

export function trackPageView(pagePath, pageTitle) {
  if (typeof window === "undefined") return;
  trackEvent("page_view", {
    page_path: pagePath || window.location.pathname,
    page_title: pageTitle || document.title,
    page_location: window.location.href,
  });
}
