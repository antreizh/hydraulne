#!/usr/bin/env python3
"""Instantané du Cadran de marée (widgets/cadran-maree.html), publié dans data/cadran/instantane.json.

Le Cadran lit en direct, à chaque ouverture, la hauteur d'eau de Guily Glaz (Hub'Eau) et le vent des trois stations
(API Météo-France 6 min). Ces requêtes peuvent prendre plusieurs secondes : le widget affiche d'abord cet instantané,
pré-chargé à 7 h, 10 h, 13 h, 16 h, 19 h et 21 h (heure de Paris, workflow « Instantané Cadran »), puis le remplace
par les mesures en direct dès qu'elles arrivent.

Format (heures en ms epoch UTC) :
  maj      : heure du passage (ISO UTC)
  gg       : Guily Glaz, 26 dernières heures   { "t0", "p": [[minutes depuis t0, hauteur en mm], ...] }
  stations : { id: { "t0", "p": [[minutes, ff m/s, dd °, rafale m/s, pmer Pa], ...] } }  (null si absent)
Une série que la source ne rend pas est reprise de l'instantané précédent.
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import urllib.request

RACINE = sys.argv[1] if len(sys.argv) > 1 else "."
SORTIE = os.path.join(RACINE, "data", "cadran", "instantane.json")
WIDGET = os.path.join(RACINE, "widgets", "cadran-maree.html")
API_6MIN = "https://public-api.meteofrance.fr/public/DPPaquetObs/v2/paquet/infrahoraire-6m?id_station={}&format=csv"
HUBEAU = "https://hubeau.eaufrance.fr/api/v2/hydrometrie/observations_tr"
DUREE = dt.timedelta(hours=26)


def num(x):
    try:
        x = str(x).strip().replace(",", ".")
        return float(x) if x != "" else None
    except ValueError:
        return None


def compacter(pts):
    """[(t_ms, v1, v2...)] -> { t0, p: [[minutes, v1, v2...]] }"""
    if not pts:
        return None
    pts.sort()
    t0 = pts[0][0]
    return {"t0": t0, "p": [[round((p[0] - t0) / 60000)] + list(p[1:]) for p in pts]}


def lire(url, headers, essais=3):
    for i in range(essais):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            print(f"  essai {i + 1} : {e}")
            time.sleep(8 * (i + 1))
    return None


def guily_glaz(depuis):
    url = (f"{HUBEAU}?code_entite=J382183001&grandeur_hydro=H&date_debut_obs={depuis:%Y-%m-%dT%H:%M:%SZ}"
           "&size=1000&sort=asc&fields=date_obs,resultat_obs&format=json")
    t = lire(url, {"Accept": "application/json"})
    pts = {}
    try:
        for r in (json.loads(t).get("data") or []) if t else []:
            if r.get("resultat_obs") is not None and r.get("date_obs"):
                pts[int(dt.datetime.fromisoformat(r["date_obs"].replace("Z", "+00:00")).timestamp() * 1000)] = r["resultat_obs"]
    except ValueError as e:
        print(f"  Hub'Eau : réponse illisible ({e})")
    # trous (ou panne de Hub'Eau) : historique archivé de l'appli (mesures reprises de Vigicrues)
    for mois in sorted({depuis.strftime("%Y-%m"), dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")}):
        f = os.path.join(RACINE, "data", "maree-guily-glaz", mois + ".csv")
        if not os.path.exists(f):
            continue
        with open(f, encoding="utf-8") as fh:
            for l in fh:
                c = l.strip().split(";")
                if len(c) < 2 or not re.match(r"\d{4}-", c[0]) or num(c[1]) is None:
                    continue
                t = dt.datetime.fromisoformat(c[0].replace("Z", "+00:00"))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=dt.timezone.utc)
                ms = int(t.timestamp() * 1000)
                if t >= depuis and ms not in pts:
                    pts[ms] = num(c[1])
    return compacter([(t, v) for t, v in pts.items()])


def station(ident, cle, depuis):
    # pas d'en-tête User-Agent personnalisé : l'API répondrait par un captcha (voir archiver_maregraphe.py)
    t = lire(API_6MIN.format(ident), {"apikey": cle, "accept": "*/*"})
    if not t or not t.strip() or t.lstrip().startswith("<"):
        return None
    pts = []
    for p in csv.DictReader(io.StringIO(t.strip()), delimiter=";"):
        p = {(k or "").strip(): v for k, v in p.items()}
        quand = str(p.get("validity_time") or p.get("reference_time") or "").strip()
        try:
            tt = dt.datetime.fromisoformat(quand.replace("Z", "+00:00"))
        except ValueError:
            continue
        if tt.tzinfo is None:
            tt = tt.replace(tzinfo=dt.timezone.utc)
        if tt < depuis:
            continue
        fx = next((num(p.get(k)) for k in ("raf10", "fxi10", "raf") if num(p.get(k)) is not None), None)
        pts.append((int(tt.timestamp() * 1000), num(p.get("ff")), num(p.get("dd")), fx, num(p.get("pmer"))))
    return compacter(pts)


def main():
    with open(WIDGET, encoding="utf-8") as f:
        txt = f.read()
    cle = re.search(r'cleApiMeteoFrance:\s*"([^"]+)"', txt).group(1)
    ids = re.findall(r'\{ nom: "[^"]+",\s*court: "[^"]+",\s*id: "(\d+)" \}', txt)
    ancien = {}
    if os.path.exists(SORTIE):
        with open(SORTIE, encoding="utf-8") as f:
            ancien = json.load(f)
    depuis = dt.datetime.now(dt.timezone.utc) - DUREE
    neuf = {"maj": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "gg": None, "stations": {}}
    print("Guily Glaz …")
    neuf["gg"] = guily_glaz(depuis) or ancien.get("gg")
    for i in ids:
        print(f"station {i} …")
        s = station(i, cle, depuis)
        if s is None:
            print(f"::warning::Cadran : station {i} indisponible, reprise de l'instantané précédent")
            s = (ancien.get("stations") or {}).get(i)
        neuf["stations"][i] = s
    if not neuf["gg"] and not any(neuf["stations"].values()):
        print("::warning::Cadran : aucune mesure, instantané inchangé")
        return
    os.makedirs(os.path.dirname(SORTIE), exist_ok=True)
    with open(SORTIE, "w", encoding="utf-8") as f:
        json.dump(neuf, f, separators=(",", ":"))
    def dern(s):
        return dt.datetime.fromtimestamp((s["t0"] + s["p"][-1][0] * 60000) / 1000, dt.timezone.utc).strftime("%d/%m %H:%M UTC") if s else "—"
    print(f"Cadran : Guily Glaz jusqu'au {dern(neuf['gg'])} · " +
          " · ".join(f"{i} jusqu'au {dern(s)}" for i, s in neuf["stations"].items()) +
          f" · {SORTIE} ({os.path.getsize(SORTIE) // 1024} Ko)")


if __name__ == "__main__":
    main()
