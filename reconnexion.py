"""Reconnexion à ADOC depuis le téléphone (ou tout appareil du réseau Tailscale), sans bureau à distance.

Le Beelink ouvre la page de connexion ADOC dans un navigateur NORMAL (comme « padel reconnecter »), mais sur un écran
virtuel (Xvfb) affiché dans Safari grâce à noVNC. Vous vous connectez vous-même (identifiant, mot de passe, code
éventuel) : le bot ne saisit et ne garde aucun mot de passe. Dès que l'accueil ADOC s'affiche, le bot copie la
session, ferme tout et fait un relevé de contrôle.

- Lancement : outil « padel_reconnecter » du connecteur Claude (« reconnecte le bot ADOC »), ou en SSH :
  padel reconnecter --distance   (affiche l'adresse à ouvrir)
- Accès : uniquement par le réseau Tailscale (écoute sur l'adresse Tailscale du Beelink), protégé par un mot de passe
  VNC à usage unique inclus dans l'adresse, et seulement pendant la reconnexion (15 minutes au plus).
- Paquets nécessaires : xvfb x11vnc novnc websockify (install-reconnexion.sh).
"""
import json, os, secrets, shutil, subprocess, sys, time
from pathlib import Path

import padel_bot as bot

DISPLAY = ":77"
VNC_PORT = 5977
WEB_PORT = int(os.environ.get("PADEL_RECONNEXION_PORT", "6077"))
LARGEUR, HAUTEUR = 600, 1050          # format portrait : lisible sur un téléphone
ETAT = bot.DATA / "reconnexion.json"
NOVNC = next((p for p in ("/usr/share/novnc", "/usr/share/webapps/novnc") if Path(p, "vnc.html").exists()), None)


def tailscale_ip_et_nom():
    try:
        st = json.loads(subprocess.run(["tailscale", "status", "--self", "--json"], capture_output=True,
                                       text=True, timeout=10).stdout)
        return st["Self"]["TailscaleIPs"][0], st["Self"]["DNSName"].rstrip(".")
    except Exception:
        return None, None


def manquants():
    out = [c for c in ("Xvfb", "x11vnc", "websockify") if not shutil.which(c)]
    if not NOVNC:
        out.append("novnc")
    return out


def url(mdp):
    ip, nom = tailscale_ip_et_nom()
    hote = nom or ip or "fab-beelink"
    return (f"http://{hote}:{WEB_PORT}/vnc.html?autoconnect=true&resize=scale&reconnect=true"
            f"&show_dot=true&password={mdp}")


def en_cours():
    """Adresse de la reconnexion en cours, ou None."""
    try:
        st = json.loads(ETAT.read_text(encoding="utf-8"))
        os.kill(st["pid"], 0)
        return st["url"]
    except (OSError, ValueError, KeyError):
        return None


def demarrer_detache():
    """Lance la reconnexion en arrière-plan (pour le connecteur Claude). Renvoie (url, message)."""
    deja = en_cours()
    if deja:
        return deja, "Une reconnexion est déjà ouverte."
    if manquants():
        return None, f"Paquets manquants sur le Beelink : {', '.join(manquants())} (lancer ./install-reconnexion.sh)."
    mdp = secrets.token_urlsafe(6)[:8]
    lien = url(mdp)
    logf = open(bot.DATA / "reconnexion.log", "w")
    subprocess.Popen([sys.executable, str(bot.HERE / "padel_bot.py"), "--login-distance"], cwd=bot.HERE,
                     env={**os.environ, "PADEL_VNC_MDP": mdp}, stdout=logf, stderr=subprocess.STDOUT,
                     start_new_session=True)
    return lien, "Reconnexion lancée."


class Ecran:
    """Écran virtuel + serveur VNC + noVNC, le temps de la connexion."""

    def __init__(self, mdp):
        self.mdp, self.procs = mdp, []

    def __enter__(self):
        manque = manquants()
        if manque:
            raise SystemExit(f"Paquets manquants : {', '.join(manque)} (lancer ./install-reconnexion.sh)")
        ip, _ = tailscale_ip_et_nom()
        if not ip:
            raise SystemExit("Tailscale ne répond pas : impossible d'exposer l'écran de connexion.")
        pwfile = bot.DATA / "vnc.mdp"
        subprocess.run(["x11vnc", "-storepasswd", self.mdp, str(pwfile)], capture_output=True, check=True)
        self.procs.append(subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", f"{LARGEUR}x{HAUTEUR}x24", "-nolisten", "tcp"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1.5)
        self.procs.append(subprocess.Popen(["x11vnc", "-display", DISPLAY, "-rfbauth", str(pwfile), "-localhost",
                                            "-rfbport", str(VNC_PORT), "-forever", "-shared", "-quiet", "-noxdamage"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1)
        # noVNC écoute seulement sur l'adresse Tailscale : invisible depuis Internet et depuis le réseau local
        self.procs.append(subprocess.Popen(["websockify", "--web", NOVNC, f"{ip}:{WEB_PORT}", f"127.0.0.1:{VNC_PORT}"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1)
        ETAT.write_text(json.dumps({"pid": os.getpid(), "url": url(self.mdp), "debut": time.time()}), encoding="utf-8")
        return {"DISPLAY": DISPLAY, "args": [f"--window-size={LARGEUR},{HAUTEUR}", "--window-position=0,0",
                                             "--force-device-scale-factor=1"]}

    def __exit__(self, *exc):
        for p in reversed(self.procs):
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                p.kill()
        for f in (ETAT, bot.DATA / "vnc.mdp"):
            try:
                f.unlink()
            except OSError:
                pass
        return False
