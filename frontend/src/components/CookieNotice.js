import React, { useEffect, useState } from "react";
import { applyCookieConsent, getSavedConsent } from "../utils/analytics";

export default function CookieNotice() {
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!getSavedConsent()) {
      setVisible(true);
    }
    const handleOpen = () => setVisible(true);
    window.addEventListener("pk:open-cookie-settings", handleOpen);
    return () => window.removeEventListener("pk:open-cookie-settings", handleOpen);
  }, []);

  if (!visible) return null;

  const handleChoice = (choice) => {
    applyCookieConsent(choice);
    setVisible(false);
  };

  return (
    <aside
      role="region"
      aria-label="Ustawienia plików cookies"
      style={{
        position: "fixed",
        left: "50%",
        bottom: "16px",
        transform: "translateX(-50%)",
        zIndex: 9999,
        width: "calc(100% - 32px)",
        maxWidth: "740px",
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
        Używamy niezbędnych cookies (logowanie, sesja, płatności) oraz opcjonalnej analityki Google (pomiar ruchu i ulepszanie aplikacji).{" "}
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
      <div style={{ display: "flex", alignItems: "center", gap: "8px", flexShrink: 0 }}>
        <button
          type="button"
          onClick={() => handleChoice("essential")}
          style={{
            border: "1px solid #DADCE0",
            borderRadius: "9999px",
            background: "#FFFFFF",
            color: "#44474F",
            fontFamily: "inherit",
            fontSize: "12.5px",
            fontWeight: 500,
            padding: "7px 14px",
            cursor: "pointer",
            whiteSpace: "nowrap",
          }}
        >
          Tylko niezbędne
        </button>
        <button
          type="button"
          onClick={() => handleChoice("all")}
          style={{
            border: "none",
            borderRadius: "9999px",
            background: "#005BBF",
            color: "#FFFFFF",
            fontFamily: "inherit",
            fontSize: "12.5px",
            fontWeight: 600,
            padding: "7px 16px",
            cursor: "pointer",
            whiteSpace: "nowrap",
          }}
        >
          Akceptuj wszystkie
        </button>
      </div>
    </aside>
  );
}
