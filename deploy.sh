#!/usr/bin/env bash
# ==============================================================================
# AI-english_buddy/deploy.sh — Budowanie Speakling (Mobile + Web) i delegacja
# publikacji na domenę główną przemokoduje.com do niezależnego przemokoduje-portal.
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORTAL_DEPLOY="$SCRIPT_DIR/../przemokoduje-portal/scripts/deploy.sh"

cd "$SCRIPT_DIR"

echo "=== 1. Budowanie aplikacji mobilnej Speakling (Expo Web) ==="
cd mobile
npx expo export --platform web
echo "=== 1b. Patching viewport (blokada pinch-zoom) ==="
python3 scripts/patch-viewport.py
cd ..

echo "=== 2. Budowanie aplikacji przeglądarkowej Speakling (React Web) ==="
REACT_APP_API_URL="" npm run build --prefix frontend

echo "=== 3. Delegacja składania i publikacji hostingu do przemokoduje-portal ==="
if [ ! -x "$PORTAL_DEPLOY" ]; then
  echo "❌ Nie znaleziono skryptu publikacji portalu: $PORTAL_DEPLOY" >&2
  exit 1
fi

exec bash "$PORTAL_DEPLOY"
