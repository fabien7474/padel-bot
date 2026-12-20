#!/usr/bin/env bash
# Webservice « contrôleur d'accès » FFT : reçoit en temps réel les réservations envoyées par ADOC.
# Service systemd permanent + adresse HTTPS publique via Tailscale Funnel (chemin /fft, à côté du connecteur Claude).
#   ./install-fft.sh          installe / met à jour et affiche l'URL à transmettre à la FFT
#   ./install-fft.sh arret    arrête le service et retire le chemin /fft de Funnel
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
touch .env
PORT="$(grep -E '^\s*PADEL_FFT_PORT=' .env | tail -1 | cut -d= -f2 || true)"; PORT="${PORT:-8791}"
UNIT="$HOME/.config/systemd/user/padel-fft.service"

if [ "${1:-}" = "arret" ]; then
  sudo tailscale funnel --https=443 --set-path=/fft off || true
  systemctl --user disable --now padel-fft.service || true
  echo "Webservice FFT arrêté et retiré d'Internet."; exit 0
fi

echo "1/4 Dépendances Python..."
.venv/bin/pip install --quiet -r requirements.txt

echo "2/4 Configuration (.env)..."
if ! grep -qE '^\s*PADEL_FFT_TOKEN=.{24,}' .env; then
  echo "PADEL_FFT_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')" >> .env
  echo "   jeton secret de l'URL créé"
fi
grep -qE '^\s*PADEL_FFT_CODE_CLUB=' .env || echo "PADEL_FFT_CODE_CLUB=50740558" >> .env
if ! grep -qE '^\s*PADEL_FFT_HMAC_KEY=.+' .env; then
  echo "   ATTENTION : PADEL_FFT_HMAC_KEY absente. Ajoutez dans .env la clé HMAC déclarée dans ADOC :"
  echo "      PADEL_FFT_HMAC_KEY=...   (puis : systemctl --user restart padel-fft)"
  echo "   Sans elle, toutes les notifications sont refusées et mises en quarantaine."
fi
TOKEN="$(grep -E '^\s*PADEL_FFT_TOKEN=' .env | tail -1 | cut -d= -f2-)"

echo "3/4 Service permanent (systemd utilisateur)..."
mkdir -p "$(dirname "$UNIT")"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=Webservice controleur d'acces FFT (padel-bot)
After=network-online.target

[Service]
WorkingDirectory=$HERE
ExecStart=$HERE/.venv/bin/python $HERE/fft_webservice.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
UNITEOF
sudo loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now padel-fft.service
systemctl --user restart padel-fft.service
sleep 3
systemctl --user --no-pager status padel-fft.service | head -5
curl -s "http://127.0.0.1:$PORT/fft/$TOKEN/notifications"; echo

echo "4/4 Accès Internet par Tailscale Funnel (HTTPS, chemin /fft)..."
sudo tailscale funnel --bg --set-path=/fft "http://127.0.0.1:$PORT/fft"
HOST="$(tailscale status --self --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
URL="https://$HOST/fft/$TOKEN/notifications"
echo
echo "URL du point d'entrée à transmettre à la FFT (à garder confidentielle) :"
echo "   $URL"
echo
echo "Test de bout en bout (notification fictive signée, via Internet) :"
echo "   .venv/bin/python fft_simuler.py --url $URL"
