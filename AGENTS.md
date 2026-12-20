---
description: Architektura i zasady równoczesnej pracy w pełnym ekosystemie przemokoduje.com (Portal + Speakling + KeepGoals + AgentOS)
---

# Ekosystem `przemokoduje.com` — Portal + Speakling + KeepGoals + AgentOS

To repozytorium jest częścią wspólnego multi-root workspace:
`/Users/przemyslawrakotny/Documents/przemokoduje/przemokoduje.code-workspace`

## Mapa projektów i portów lokalnych (zero kolizji)

| Projekt | Katalog | Rola / Stack | Lokalny adres | Produkcja |
| :--- | :--- | :--- | :--- | :--- |
| **Portal Hub** | `../przemokoduje-portal` | Nadrzędny hub domeny (`public/` + `firebase.json` + składanie `dist/`) | `http://localhost:4000` | `https://przemokoduje.com` |
| **Speakling Web** | `../AI-english_buddy/frontend` | Aplikacja składowa: React 19 (CRA) + Firebase | `http://localhost:3001` | `https://przemokoduje.com/speakling` |
| **Speakling Mobile** | `../AI-english_buddy/mobile` | Aplikacja składowa: Expo Web (React Native) | `http://localhost:8081` | `https://przemokoduje.com/speakling/mobile/` |
| **Speakling API** | `../AI-english_buddy/backend` | Flask + Python + Firestore | `http://localhost:5001` | `https://speakling-backend-7oxagwenuq-lm.a.run.app` |
| **KeepGoals API** | `../keepGoals` (`src/`) | Aplikacja składowa: FastAPI + Python 3.11 + Firestore | `http://localhost:8000` (`/docs`) | `https://keepgoals-backend-4xdeb72jzq-ew.a.run.app` |
| **KeepGoals Web** | `../keepGoals/frontend` | React 19 + Vite + Firebase | `https://localhost:5173/keepgoals/` | `https://przemokoduje.com/keepgoals/` |
| **AgentOS** | `../BiuraNieruchomosci_AI` | Aplikacja składowa: Next.js 16 + Firebase + Gemini (`@google/genai`) | `http://localhost:3000` | `https://agent.przemokoduje.com` |

## Własność domeny i projekty Google Cloud / Firebase (1:1 z 4 folderami — NIE MIESZAĆ KLUCZY!)

- **Portal Hub (`przemokoduje-portal`) — JEDYNY właściciel domeny `przemokoduje.com`:**
  - **Jedyne źródło prawdy strony startowej:** `przemokoduje-portal/public/` (`index.html`, `przemokoduje-wordmark.jpg`, `przemokoduje-favicon.png`, `favicon.png`).
  - **Jedyna konfiguracja Firebase Hosting domeny głównej:** `przemokoduje-portal/firebase.json` → projekt **`speakling-live-temp`** (Display Name w konsoli: **`przemokoduje-portal`**, plan Spark bez billingu).
  - Centralny skrypt składania i wdrożenia: `cd /Users/przemyslawrakotny/Documents/przemokoduje/przemokoduje-portal && ./scripts/deploy.sh` (lub skrót `bash /Users/przemyslawrakotny/Documents/przemokoduje/deploy-portal.sh`).
- **Speakling (`AI-english_buddy`) — projekt `ai-english-buddy-150e5` (100% Speakling):**
  - Firebase Auth + Firestore + Cloud Run (`speakling-backend`, `europe-central2`).
  - Wdrożenie frontend + mobile: `cd /Users/przemyslawrakotny/Documents/przemokoduje/AI-english_buddy && ./deploy.sh` (buduje Speakling i deleguje publikację hostingu do `przemokoduje-portal`).
  - Wdrożenie backendu: `cd /Users/przemyslawrakotny/Documents/przemokoduje/AI-english_buddy && ./deploy-backend.sh`.
- **KeepGoals (`keepGoals`) — projekt `ai-buddy-app-471817` (100% KeepGoals):**
  - Firebase Auth + Firestore + Storage + Cloud Run (`keepgoals-backend`, `europe-west1`) + redirect `keepgoals.przemokoduje.com`.
  - Wdrożenie: `cd /Users/przemyslawrakotny/Documents/przemokoduje/keepGoals && ./deploy.sh all` (lub `frontend` / `backend` — frontend deleguje publikację `/keepgoals` do `przemokoduje-portal`).
- **AgentOS (`BiuraNieruchomosci_AI`) — projekt `biura-nieruchomosci-ai` (100% AgentOS):**
  - Firebase Auth + Firestore + Storage + Cloud Run (`agentos`, `europe-central2`) + Hosting (`biura-nierucci-ai` → `agent.przemokoduje.com`).
  - Ciasteczko sesyjne MUSI nazywać się **`__session`** (wymóg Firebase Hosting CDN przy proxy do Cloud Run).
  - Wdrożenie: `cd /Users/przemyslawrakotny/Documents/przemokoduje/BiuraNieruchomosci_AI && ./deploy.sh`.

## Zasady pracy i integracji w ekosystemie

1. **Równoczesne uruchamianie lokalnie:** używaj `bash /Users/przemyslawrakotny/Documents/przemokoduje/start-ecosystem.sh` (domyślnie `all`, albo wybrane usługi, np. `portal keepgoals agentos` lub `portal speakling`).
2. **Osobne projekty Firebase Auth (AgentOS ↔ KeepGoals):** AgentOS (`biura-nieruchomosci-ai`) i KeepGoals (`ai-buddy-app-471817`) mają osobne pule UID w Firebase Auth. Komunikacja backend-to-backend (Next.js API Route ↔ FastAPI) używa dedykowanego klucza integracyjnego (`X-Integration-Key` / `INTEGRATION_API_KEY`) oraz mapowania po zweryfikowanym adresie `email`.
3. **Adresy środowiskowe i CORS:**
   - W AgentOS korzystaj z `process.env.KEEPGOALS_API_URL` (lokalnie `http://127.0.0.1:8000`, na produkcji `https://keepgoals-backend-4xdeb72jzq-ew.a.run.app`) oraz `process.env.NEXT_PUBLIC_KEEPGOALS_URL` (`https://przemokoduje.com/keepgoals`).
   - W KeepGoals utrzymuj `https://agent.przemokoduje.com` i `http://localhost:3000` w `ALLOWED_ORIGINS`.
4. **Niezależne repozytoria Git:** commituj i pushuj zmiany osobno w:
   - `przemokoduje-portal` (nadrzędny hub domeny)
   - `AI-english_buddy` (`przemekoduje/AI-English-Buddy`)
   - `keepGoals` (`przemekoduje/keepGoals`)
   - `BiuraNieruchomosci_AI` (`przemekoduje/agent-os`)
