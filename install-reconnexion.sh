#!/usr/bin/env bash
# Reconnexion à ADOC depuis le téléphone : paquets pour l'écran virtuel (Xvfb), le serveur VNC et noVNC.
# Ensuite : demander à Claude « reconnecte le bot ADOC » (connecteur Padel), ou en SSH : padel reconnecter --distance
set -euo pipefail
cd "$(dirname "$0")"
sudo apt-get install -y -qq xvfb x11vnc novnc websockify >/dev/null
for c in Xvfb x11vnc websockify; do command -v "$c" >/dev/null && echo "  OK  $c" || echo "  KO  $c"; done
[ -f /usr/share/novnc/vnc.html ] && echo "  OK  noVNC" || echo "  KO  noVNC (/usr/share/novnc/vnc.html introuvable)"
systemctl --user restart padel-mcp.service 2>/dev/null && echo "  OK  connecteur Claude redémarré (outil padel_reconnecter)" || true
echo
echo "Test : padel reconnecter --distance   (affiche l'adresse à ouvrir sur le téléphone, Tailscale connecté)"
