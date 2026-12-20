import React, { useEffect, useState } from "react";

const STORAGE_KEY = "przemokoduje_cookie_notice_v1";
const COOKIE_NAME = "pk_cookie_notice";

function hasAcceptedNotice() {
  if (typeof window === "undefined") return true;
  try {
    if (document.cookie.includes(`${COOKIE_NAME}=1`)) return true;
  } catch (e) {}
  try {
    if (window.localStorage && window.localStorage.getItem(STORAGE_KEY) === "accepted") {
      return true;
    }
  } catch (e) {}
  return false;
}

function saveAcceptedNotice() {
  try {
    const isProd = /(^|\.)przemokoduje\.com$/i.test(window.location.hostname);
    let cookieStr = `${COOKIE_NAME}=1; Path=/; Max-Age=31536000; SameSite=Lax`;
    if (isProd) cookieStr += "; Domain=.przemokoduje.com; Secure";
    document.cookie = cookieStr;
  } catch (e) {}
  try {
    if (window.localStorage) {
      window.localStorage.setItem(STORAGE_KEY, "accepted");
    }
  } catch (e) {}
}

export default function CookieNotice() {
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!hasAcceptedNotice()) {
      setVisible(true);
    }
  }, []);

  if (!visible) return null;

  const handleAccept = () => {
    saveAcceptedNotice();
    setVisible(false);
  };

  return (
    <aside
      role="region"
      aria-label="Informacja o plikach cookies"
      style={{
        position: "fixed",
        left: "50%",
        bottom: "16px",
        transform: "translateX(-50%)",
        zIndex: 9999,
        width: "calc(100% - 32px)",
        maxWidth: "700px",
        background: "rgba(255, 255, 255, 0.96)",
        backdropFilter: "blur(12px)",
        WebkitBackdropFilter: "blur(12px)",
        border: "1px solid rgba(218, 220, 224, 0.9)",
        borderRadius: "16px",
        boxShadow: "0 8px 28px rgba(15, 23, 42, 0.08)",
        padding: "12px 16px",
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "14px",
        flexWrap: "wrap",
        fontFamily: "'Commissioner', -apple-system, BlinkMacSystemFont, sans-serif",
        fontSize: "13px",
        lineHeight: 1.45,
        color: "#44474F",
      }}
    >
      <div style={{ flex: "1 1 280px" }}>
        Korzystamy z niezbędnych plików cookies i pamięci przeglądarki (logowanie, sesja, płatności), aby aplikacje działały poprawnie.{" "}
        <a
          href="https://przemokoduje.com/privacy.html#cookies"
          target="_blank"
          rel="noopener noreferrer"
          style={{
            color: "#005BBF",
            textDecoration: "none",
            fontWeight: 500,
            whiteSpace: "nowrap",
          }}
        >
          Polityka prywatności i cookies
        </a>
      </div>
      <button
        type="button"
        onClick={handleAccept}
        style={{
          flexShrink: 0,
          border: "none",
          borderRadius: "9999px",
          background: "#005BBF",
          color: "#FFFFFF",
          fontFamily: "inherit",
          fontSize: "12.5px",
          fontWeight: 600,
          padding: "7px 16px",
          cursor: "pointer",
        }}
      >
        Rozumiem
      </button>
    </aside>
  );
}
