"""Webservice « contrôleur d'accès » FFT : reçoit en temps réel les réservations du club envoyées par ADOC.

Spécification : « Intégration du contrôleur d'accès » FFT V3.2 (28/09/2026). La FFT appelle notre URL HTTPS en POST
(application/vnd.fft+json) à chaque création, modification ou annulation de réservation. Chaque notification est signée :
hmac = base64(HMAC-SHA1(clé du club, chaîne)), avec
  chaîne = <idReservation>_<codeClub>_<idCourt>_<date>_<heureDebut>_<heureFin>_<idJoueur1>_<idJoueur2>_<idJoueur3>_<idJoueur4>_<deleted>
  (« null » pour un joueur absent ; les 4 joueurs à null pour une réservation externe ; deleted = true/false).

Ce que fait le service :
- signature valide : la notification, réduite au strict nécessaire (court, horaires, identifiants et noms des joueurs ;
  ni e-mail, ni portable, ni badge), est ajoutée à l'historique permanent (type fft_notification), et l'état courant
  de chaque réservation est tenu dans DATA/fft-reservations.json (versions successives des joueurs) ;
- signature invalide ou autre club : rien n'entre dans l'historique ; la notification réduite va en quarantaine
  (DATA/fft-quarantaine.jsonl) pour le diagnostic, et la réponse est 403.
- PADEL_FFT_BRUT=oui (phase de test uniquement) : copie intégrale des notifications dans DATA/fft-brut.jsonl.

La documentation FFT comporte des ambiguïtés (« null _null », pas de « _ » avant <deleted> dans la formule générale,
champ " heureFin" avec une espace) : plusieurs variantes de chaîne sont essayées et celle qui correspond est journalisée.

Écoute sur 127.0.0.1:PADEL_FFT_PORT (8791). Exposé par Tailscale Funnel sous https://<machine>.ts.net/fft/<PADEL_FFT_TOKEN>/notifications
(install-fft.sh). GET sur la même adresse : test de disponibilité.
"""
import base64, gzip, hashlib, hmac, json, os, sys, threading
from datetime import datetime, timezone

import padel_bot as bot
import history

TOKEN = os.environ.get("PADEL_FFT_TOKEN", "")
PORT = int(os.environ.get("PADEL_FFT_PORT", "8791"))
CODE_CLUB = os.environ.get("PADEL_FFT_CODE_CLUB", "").replace(" ", "")
BRUT = os.environ.get("PADEL_FFT_BRUT", "non").strip().lower() in ("oui", "1", "true", "yes")
ETAT = bot.DATA / "fft-reservations.json"
QUARANTAINE = bot.DATA / "fft-quarantaine.jsonl"
BRUT_FILE = bot.DATA / "fft-brut.jsonl"
_lock = threading.Lock()


def hmac_key():
    """Clé HMAC du club (PADEL_FFT_HMAC_KEY), relue à chaque appel : on peut la changer dans .env sans redémarrer."""
    key = os.environ.get("PADEL_FFT_HMAC_KEY", "")
    env = bot.HERE / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith("PADEL_FFT_HMAC_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
    return key


# ---------- signature ----------

def _s(v):
    """Valeur telle qu'elle apparaît dans la chaîne signée."""
    if v is None or v == "":
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def chains(n):
    """Variantes plausibles de la chaîne signée (la documentation n'est pas univoque)."""
    j = [_s(n.get(f"idJoueur{i}")) for i in range(1, 5)]
    head = [_s(n.get(k)) for k in ("idReservation", "codeClub", "idCourt", "date", "heureDebut", "heureFin")]
    deleted = _s(bool(n.get("delete")))
    return {"standard": "_".join(head + j + [deleted]),            # formule des exemples
            "sans_sep_deleted": "_".join(head + j) + deleted}     # formule générale à la lettre


def _keys(key):
    yield "texte", key.encode("utf-8")
    try:
        raw = base64.b64decode(key, validate=True)
        if raw:
            yield "base64", raw
    except Exception:
        pass


def check_hmac(n, key):
    """Renvoie le nom de la variante reconnue, ou None si la signature ne correspond à aucune."""
    got = (n.get("hmac") or "").strip()
    if not key or not got:
        return None
    for kname, kbytes in _keys(key):
        for cname, chain in chains(n).items():
            sig = base64.b64encode(hmac.new(kbytes, chain.encode("utf-8"), hashlib.sha1).digest()).decode()
            if hmac.compare_digest(sig, got):
                return f"{cname}/{kname}"
    return None


def sign(n, key, variant="standard"):
    """Signature d'une notification (utilisée par le simulateur et les tests)."""
    return base64.b64encode(hmac.new(key.encode("utf-8"), chains(n)[variant].encode("utf-8"), hashlib.sha1).digest()).decode()


# ---------- données ----------

def normalize(payload):
    """Clés sans espaces parasites (" heureFin" dans la documentation)."""
    return {str(k).strip(): v for k, v in payload.items()}


def minimal(n):
    """Ce qu'on garde : pas d'e-mail, de portable, de badge, de sexe ni de consentement CNIL."""
    hh = lambda v: (v or "")[11:16] if isinstance(v, str) and len(v) >= 16 else v
    joueurs = []
    for i in range(1, 5):
        if n.get(f"idJoueur{i}") is not None or n.get(f"nomJoueur{i}"):
            joueurs.append({"id": n.get(f"idJoueur{i}"), "nom": n.get(f"nomJoueur{i}"), "prenom": n.get(f"prenomJoueur{i}")})
    return {"idReservation": n.get("idReservation"), "typeSource": n.get("type"), "codeClub": n.get("codeClub"),
            "idCourt": n.get("idCourt"), "court": n.get("codeCourt"),
            "date": (n.get("date") or "")[:10], "debut": hh(n.get("heureDebut")), "fin": hh(n.get("heureFin")),
            "joueurs": joueurs, "externe": not joueurs, "annulation": bool(n.get("delete"))}


def _append_jsonl(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def update_state(m, at):
    """État courant par réservation : première et dernière notification, versions successives des joueurs."""
    with _lock:
        try:
            etat = json.loads(ETAT.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            etat = {}
        rid = str(m["idReservation"])
        cur = etat.get(rid)
        noms = [f'{j.get("prenom") or ""} {j.get("nom") or ""}'.strip() for j in m["joueurs"]]
        if not cur:
            cur = etat[rid] = {"premiere": at, "court": m["court"], "date": m["date"], "debut": m["debut"], "fin": m["fin"],
                               "versions": []}
            action = "annulation" if m["annulation"] else "creation"
        else:
            action = "annulation" if m["annulation"] else "modification"
        cur.update(derniere=at, annulee=m["annulation"], court=m["court"], date=m["date"], debut=m["debut"], fin=m["fin"])
        if not cur["versions"] or cur["versions"][-1]["joueurs"] != noms or m["annulation"]:
            cur["versions"].append({"at": at, "joueurs": noms, "annulation": m["annulation"]})
        # ménage : on garde 30 jours après la date du créneau (l'historique permanent garde tout)
        lim = (datetime.now(bot.PARIS).date().toordinal() - 30)
        for k in [k for k, v in etat.items() if v.get("date") and datetime.fromisoformat(v["date"]).toordinal() < lim]:
            del etat[k]
        ETAT.parent.mkdir(parents=True, exist_ok=True)
        tmp = ETAT.with_suffix(".tmp")
        tmp.write_text(json.dumps(etat, ensure_ascii=False), encoding="utf-8")
        tmp.replace(ETAT)
        return action


def handle(payload):
    """Traite une notification décodée. Renvoie (code HTTP, réponse)."""
    at = datetime.now(timezone.utc).isoformat()
    n = normalize(payload)
    if BRUT:
        _append_jsonl(BRUT_FILE, {"recu": at, "notification": n})
    m = minimal(n)
    variant = check_hmac(n, hmac_key())
    autre_club = CODE_CLUB and str(n.get("codeClub", "")).replace(" ", "") != CODE_CLUB
    if not variant or autre_club:
        motif = "autre club" if autre_club and variant else ("clé HMAC absente" if not hmac_key() else "signature invalide")
        _append_jsonl(QUARANTAINE, {"recu": at, "motif": motif, "notification": m, "hmac": n.get("hmac")})
        bot.log(f"FFT : notification {m['idReservation']} refusée ({motif})")
        return 403, {"status": "refused", "reason": motif}
    action = update_state(m, at)
    history.append(bot.OUT / "historique", [{"type": "fft_notification", "at": at, "action": action,
                                               "reservation": m, "signature": variant}])
    bot.log(f"FFT : {action} réservation {m['idReservation']} ({m['court']} {m['date']} {m['debut']}-{m['fin']}, "
            f"{len(m['joueurs'])} joueur(s), signature {variant})")
    return 200, {"status": "ok"}


# ---------- serveur HTTP ----------

def app():
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse, PlainTextResponse
    from starlette.routing import Route

    async def notifications(request):
        if request.path_params.get("token") != TOKEN:
            return PlainTextResponse("Not found", status_code=404)
        if request.method == "GET":
            return PlainTextResponse("Contrôleur d'accès Annecy Tennis : prêt.")
        body = await request.body()
        if request.headers.get("content-encoding", "").lower() == "gzip" or body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        try:
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("objet JSON attendu")
        except Exception as e:
            bot.log(f"FFT : notification illisible ({type(e).__name__})")
            return JSONResponse({"status": "error", "reason": "JSON invalide"}, status_code=400)
        try:
            code, resp = handle(payload)
        except Exception as e:
            bot.log(f"FFT : erreur de traitement {type(e).__name__}: {e}")
            return JSONResponse({"status": "error"}, status_code=500)
        return JSONResponse(resp, status_code=code)

    routes = [Route(p, notifications, methods=["GET", "POST"])
              # Funnel monté sur /fft : selon la version de Tailscale, le préfixe est transmis ou retiré
              for p in ("/fft/{token}/notifications", "/{token}/notifications")]
    return Starlette(routes=routes)


if __name__ == "__main__":
    if len(TOKEN) < 24:
        sys.exit("PADEL_FFT_TOKEN absent ou trop court dans .env : lancez ./install-fft.sh")
    if not hmac_key():
        bot.log("FFT : PADEL_FFT_HMAC_KEY absente dans .env : toutes les notifications iront en quarantaine")
    import uvicorn
    bot.log(f"Webservice contrôleur d'accès FFT démarré sur le port {PORT}")
    uvicorn.run(app(), host="127.0.0.1", port=PORT, log_level="warning", proxy_headers=True)
