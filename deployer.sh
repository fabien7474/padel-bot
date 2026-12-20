#!/usr/bin/env bash
# Déploie les changements sur le Beelink en une seule commande, depuis le poste de développement (x1gen10).
#   ./deployer.sh "message"   commite tous les changements, pousse sur GitHub, met à jour le Beelink, vérifie
#   ./deployer.sh             pousse les commits déjà faits (s'il y en a), met à jour le Beelink, vérifie
# Machine cible : PADEL_BEELINK (défaut fab-beelink), jointe en SSH par Tailscale.
# Vérifications : version installée = version poussée, code Python compilable, services redémarrés,
# « padel statut », rapport joignable sur le réseau Tailscale, et depuis Internet (en passant par le DNS public,
# donc hors Tailscale) : connecteur Claude et webservice FFT joignables, clé secrète exigée, rapport NON exposé.
# Les clés secrètes du .env du Beelink sont lues en mémoire pour les tests et ne sont jamais affichées.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
BEELINK="${PADEL_BEELINK:-fab-beelink}"
BRANCHE="main"
KO=0
etape() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()    { printf '  \033[32mOK\033[0m  %s\n' "$*"; }
ko()    { printf '  \033[31mKO\033[0m  %s\n' "$*"; KO=1; }
info()  { printf '  --  %s\n' "$*"; }
stop()  { printf '\n\033[31mArrêt : %s\033[0m\n' "$*"; exit 1; }

[ "$(hostname -s)" != "${BEELINK%%.*}" ] || stop "à lancer depuis le poste de développement, pas depuis le Beelink."

# 1. GitHub ---------------------------------------------------------------------------------------------
etape "1. GitHub"
[ "$(git rev-parse --abbrev-ref HEAD)" = "$BRANCHE" ] || stop "vous n'êtes pas sur la branche $BRANCHE (le Beelink suit $BRANCHE)."
if [ -n "$(git status --porcelain)" ]; then
  if [ $# -lt 1 ] || [ -z "$1" ]; then
    git status --short | sed 's/^/  /'
    stop "changements non commités. Relancez avec un message : ./deployer.sh \"ce qui change\""
  fi
  git add -A
  git commit --quiet -m "$1" || stop "le commit a échoué."
  ok "commit : $1"
fi
git fetch --quiet origin "$BRANCHE" || stop "GitHub injoignable."
git merge-base --is-ancestor "origin/$BRANCHE" HEAD \
  || stop "GitHub contient des commits absents d'ici : git pull --rebase, puis relancez."
if [ "$(git rev-parse HEAD)" = "$(git rev-parse "origin/$BRANCHE")" ]; then
  info "rien de nouveau à pousser"
else
  git push --quiet origin "$BRANCHE" || stop "le push a échoué."
  ok "poussé sur GitHub"
fi
VERSION="$(git rev-parse HEAD)"
info "version à déployer : $(git log -1 --format='%h %s')"

# 2. Beelink --------------------------------------------------------------------------------------------
etape "2. Mise à jour du Beelink ($BEELINK)"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$BEELINK" true 2>/dev/null \
  || stop "connexion SSH impossible à $BEELINK (Beelink éteint, Tailscale coupé ou clé SSH absente)."

# Le script distant écrit ses lignes OK/KO lui-même ; son code de sortie dit s'il a tout réussi.
ssh -o BatchMode=yes "$BEELINK" bash -s -- "$VERSION" <<'DISTANT'
set -uo pipefail
VOULU="$1"; R=0
ok() { printf '  \033[32mOK\033[0m  %s\n' "$*"; }
ko() { printf '  \033[31mKO\033[0m  %s\n' "$*"; R=1; }
PADEL="$HOME/.local/bin/padel"
[ -e "$PADEL" ] || { ko "commande padel absente sur le Beelink (./install-linux.sh)"; exit 1; }
cd "$(dirname "$(readlink -f "$PADEL")")" || exit 1
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  ko "fichiers modifiés directement sur le Beelink : mise à jour annulée"
  git status --short --untracked-files=no | sed 's/^/      /'
  exit 1
fi
AVANT="$(git rev-parse HEAD)"
"$PADEL" maj >/tmp/padel-maj.log 2>&1 || { ko "padel maj a échoué :"; sed 's/^/      /' /tmp/padel-maj.log; exit 1; }
APRES="$(git rev-parse HEAD)"
[ "$APRES" = "$VOULU" ] && ok "version installée : $(git log -1 --format='%h %s')" \
  || { ko "le Beelink est en $(git rev-parse --short HEAD), attendu ${VOULU:0:7}"; exit 1; }
CHANGES="$(git diff --name-only "$AVANT" "$APRES")"
[ -z "$CHANGES" ] && ok "déjà à jour, aucun fichier changé" || printf '  --  fichiers changés : %s\n' "$(echo $CHANGES)"
.venv/bin/python -m py_compile *.py && ok "code Python compilable" || ko "erreur de syntaxe Python"
# Les services gardent l'ancien code en mémoire : on les redémarre si du Python ou les dépendances ont changé.
if echo "$CHANGES" | grep -qE '\.py$|requirements\.txt'; then
  for s in padel-mcp padel-fft; do
    [ -f "$HOME/.config/systemd/user/$s.service" ] || continue
    systemctl --user restart "$s"; sleep 3
    systemctl --user is-active --quiet "$s" && ok "service $s redémarré" \
      || { ko "service $s arrêté après redémarrage :"; journalctl --user -u "$s" -n 8 --no-pager | sed 's/^/      /'; }
  done
fi
if echo "$CHANGES" | grep -qE '^install-linux\.sh$|^taches/'; then
  printf '  \033[33m!!\033[0m  install-linux.sh ou taches/ ont changé : relancez ./install-linux.sh sur le Beelink pour la crontab\n'
fi
echo; "$PADEL" statut | sed 's/^/  /'
exit $R
DISTANT
[ $? -eq 0 ] || KO=1

# 3. Accès ----------------------------------------------------------------------------------------------
etape "3. Accès au rapport et accès Internet"
# Nom Tailscale, adresse Tailscale et clés secrètes, lus sur le Beelink, gardés en mémoire seulement.
mapfile -t SECRETS < <(ssh -o BatchMode=yes "$BEELINK" 'cd "$(dirname "$(readlink -f ~/.local/bin/padel)")" || exit
  tailscale status --self --json | python3 -c "import json,sys; print(json.load(sys.stdin)[\"Self\"][\"DNSName\"].rstrip(\".\"))"
  tailscale ip -4 | head -1
  for k in PADEL_MCP_TOKEN PADEL_FFT_TOKEN; do printf "%s\n" "$(grep -E "^\s*$k=" .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d "\"'\'' \r")"; done')
HOTE="${SECRETS[0]:-}"; TSIP="${SECRETS[1]:-}"; MCP="${SECRETS[2]:-}"; FFT="${SECRETS[3]:-}"
[ -n "$HOTE" ] || { ko "nom Tailscale du Beelink introuvable"; HOTE=x.invalid; }

# Rapport : servi uniquement sur l'adresse Tailscale du Beelink. On la vise directement, car sur le réseau
# local le nom du Beelink peut désigner son adresse locale, où le rapport n'est pas servi.
if [ -n "$TSIP" ]; then
  CODE="$(curl -s -o /dev/null -m 10 -w '%{http_code}' --resolve "$HOTE:80:$TSIP" "http://$HOTE/padel-rapport.html")"
  [ "$CODE" = 200 ] && ok "rapport joignable sur le réseau Tailscale (http://${HOTE%%.*}/)" \
    || ko "rapport injoignable sur Tailscale (HTTP $CODE) : ce poste est-il connecté à Tailscale ? sinon ./publier-rapport.sh sur le Beelink"
else
  ko "adresse Tailscale du Beelink introuvable"
fi

# Adresse publique via un DNS public (Cloudflare) : le test passe par Internet même si ce poste est sur Tailscale.
IP="$(curl -s -m 10 -H 'accept: application/dns-json' "https://cloudflare-dns.com/dns-query?name=$HOTE&type=A" \
  | python3 -c 'import json,sys
try: a=[r["data"] for r in json.load(sys.stdin).get("Answer",[]) if r.get("type")==1]
except Exception: a=[]
print(a[0] if a else "")')"
if [ -z "$IP" ]; then
  ko "$HOTE sans adresse publique : Funnel n'est pas actif (./install-mcp.sh)"
else
  info "adresse publique de $HOTE : $IP (Funnel)"
  pub() { curl -s -o /dev/null -m 20 -w '%{http_code}' --resolve "$HOTE:443:$IP" "$@"; }
  if [ -n "$MCP" ]; then
    CODE="$(pub -X POST "https://$HOTE/$MCP/mcp" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
      -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"deployer","version":"1"}}}')"
    [ "$CODE" = 200 ] && ok "connecteur Claude joignable depuis Internet" || ko "connecteur Claude injoignable depuis Internet (HTTP $CODE)"
    CODE="$(pub -X POST "https://$HOTE/mauvaise-cle-de-test-0000000000/mcp" -H 'Content-Type: application/json' -d '{}')"
    [ "$CODE" = 404 ] && ok "connecteur refusé sans la bonne clé (404)" || ko "réponse inattendue sans la bonne clé (HTTP $CODE)"
  else
    info "connecteur Claude non installé (pas de PADEL_MCP_TOKEN)"
  fi
  if [ -n "$FFT" ]; then
    CODE="$(pub "https://$HOTE/fft/$FFT/notifications")"
    [ "$CODE" = 200 ] && ok "webservice FFT joignable depuis Internet" || ko "webservice FFT injoignable depuis Internet (HTTP $CODE)"
  else
    info "webservice FFT non installé (pas de PADEL_FFT_TOKEN)"
  fi
  CODE="$(pub "https://$HOTE/padel-rapport.html")"
  [ "$CODE" != 200 ] && ok "rapport non exposé sur Internet (données personnelles)" || ko "le rapport est visible depuis Internet ! (HTTP 200)"
fi
unset MCP FFT SECRETS

etape "Résultat"
if [ "$KO" = 0 ]; then printf '  \033[32mDéploiement réussi.\033[0m\n'; else printf '  \033[31mDéploiement terminé avec des erreurs (voir KO ci-dessus).\033[0m\n'; fi
exit $KO
