"""Simulateur de notifications FFT, pour tester le webservice contrôleur d'accès sans attendre la FFT.

Envoie des notifications au format de la documentation V3.2, signées avec la clé HMAC du club (PADEL_FFT_HMAC_KEY),
avec des joueurs FICTIFS.

  .venv/bin/python fft_simuler.py                       création d'une réservation (2 joueurs fictifs) en local
  .venv/bin/python fft_simuler.py --scenario abus       réservation avec invités, remplacés ensuite par un adhérent, puis annulée
  .venv/bin/python fft_simuler.py --annuler 900000001   annulation
  .venv/bin/python fft_simuler.py --url https://<machine>.ts.net/fft/<jeton>/notifications   via Internet (Funnel)
  .venv/bin/python fft_simuler.py --mauvaise-cle        signature fausse : doit être refusée (403)
"""
import argparse, json, os, random, time, urllib.request
from datetime import datetime, timedelta

import padel_bot as bot
import fft_webservice as ws

JOUEURS = [(910000001, "MARTIN", "Alice"), (910000002, "DURAND", "Bruno"), (910000003, "PETIT", "Chloé"),
           (910000004, "LEROY", "David")]


def notif(rid, court=(49739, "Padel 2"), jour=None, heure="18:45", fin="20:00", joueurs=(), delete=False):
    jour = jour or (datetime.now(bot.PARIS) + timedelta(days=7)).strftime("%Y-%m-%d")
    n = {"idReservation": rid, "type": "ADOC", "codeClub": ws.CODE_CLUB or "50740558", "nomClub": "ANNECY TENNIS",
         "idCourt": court[0], "codeCourt": court[1], "date": f"{jour}T00:00:00.000",
         "heureDebut": f"{jour}T{heure}:00.000", "heureFin": f"{jour}T{fin}:00.000"}
    for i, j in enumerate(joueurs, 1):
        n.update({f"idJoueur{i}": j[0], f"nomJoueur{i}": j[1], f"prenomJoueur{i}": j[2],
                  f"emailJoueur{i}": "fictif@example.org", f"portableJoueur{i}": "0600000000"})
    n["delete"] = delete
    return n


def send(url, n, key):
    n = {**n, "hmac": ws.sign(n, key)}
    req = urllib.request.Request(url, data=json.dumps(n).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/vnd.fft+json",
                                          "Accept": "application/vnd.fft+json;version=1;charset=UTF-8"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            code, body = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read().decode()
    print(f"{'annulation' if n['delete'] else 'réservation'} {n['idReservation']} -> HTTP {code} {body}")
    return code


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=f"http://127.0.0.1:{ws.PORT}/fft/{ws.TOKEN}/notifications")
    ap.add_argument("--scenario", choices=["simple", "abus"], default="simple")
    ap.add_argument("--annuler", type=int)
    ap.add_argument("--mauvaise-cle", action="store_true")
    a = ap.parse_args()
    key = "cle-volontairement-fausse" if a.mauvaise_cle else ws.hmac_key()
    if not key:
        raise SystemExit("PADEL_FFT_HMAC_KEY absente de .env")
    rid = a.annuler or random.randint(900000000, 999999999)
    if a.annuler:
        send(a.url, notif(rid, delete=True), key)
    elif a.scenario == "simple":
        send(a.url, notif(rid, joueurs=JOUEURS[:2]), key)
    else:
        # réservation à J-7 avec 3 invités (seul le réservant est identifié), puis invités remplacés, puis annulation
        send(a.url, notif(rid, joueurs=JOUEURS[:1]), key)
        time.sleep(1)
        send(a.url, notif(rid, joueurs=JOUEURS), key)
        time.sleep(1)
        send(a.url, notif(rid, joueurs=JOUEURS, delete=True), key)
