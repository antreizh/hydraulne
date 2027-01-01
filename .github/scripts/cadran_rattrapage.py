#!/usr/bin/env python3
"""Le pré-chargement du Cadran est-il dû ? Affiche « oui » ou « non ».

Pré-chargement demandé à 7 h, 10 h, 13 h, 16 h, 19 h et 21 h (heure de Paris), le 02/12/2026.
Depuis le 01/01/2027, un horaire manqué est rattrapé : GitHub saute souvent les passages programmés
(le 01/01/2027, aucun passage entre 21 h 42 la veille et 11 h), si bien qu'un passage strictement calé sur
l'horaire laissait le widget sans instantané pendant une demi-journée.
Règle : « oui » si l'instantané publié (champ maj de data/cadran/instantane.json) est plus ancien que le dernier
horaire atteint (20 min de tolérance avant l'horaire), « non » sinon.
Usage : cadran_rattrapage.py [chemin du dépôt]  — sans chemin, l'instantané est lu sur GitHub (branche main).
"""
import datetime as dt
import json
import os
import sys
import urllib.request
from zoneinfo import ZoneInfo

HORAIRES = (7, 10, 13, 16, 19, 21)          # heures de Paris
AVANCE = dt.timedelta(minutes=20)           # un passage jusqu'à 20 min avant l'horaire compte pour cet horaire
PARIS = ZoneInfo("Europe/Paris")


def dernier_horaire(maintenant):
    """Dernier horaire de pré-chargement atteint (avec l'avance tolérée), en heure de Paris."""
    n = maintenant.astimezone(PARIS) + AVANCE
    for jour in (0, 1):
        d = (n - dt.timedelta(days=jour)).date()
        for h in sorted(HORAIRES, reverse=True):
            t = dt.datetime(d.year, d.month, d.day, h, tzinfo=PARIS)
            if t <= n:
                return t
    return None


def maj_instantane(depot):
    try:
        if depot:
            with open(os.path.join(depot, "data", "cadran", "instantane.json"), encoding="utf-8") as f:
                j = json.load(f)
        else:
            repo = os.environ.get("GITHUB_REPOSITORY", "antreizh/hydraulne")
            url = "https://raw.githubusercontent.com/%s/main/data/cadran/instantane.json" % repo
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Cache-Control": "no-cache"}), timeout=30) as r:
                j = json.load(r)
        return dt.datetime.fromisoformat(j["maj"].replace("Z", "+00:00"))
    except Exception as e:                  # instantané absent ou illisible : on le refait
        print("Instantané illisible :", e, file=sys.stderr)
        return None


def main():
    maintenant = dt.datetime.now(dt.timezone.utc)
    cible = dernier_horaire(maintenant)
    maj = maj_instantane(sys.argv[1] if len(sys.argv) > 1 else "")
    du = maj is None or maj < cible - AVANCE
    print("Heure de Paris %s · horaire %s · instantané du %s → %s" % (
        maintenant.astimezone(PARIS).strftime("%d/%m %H:%M"), cible.strftime("%d/%m %H:%M"),
        maj.astimezone(PARIS).strftime("%d/%m %H:%M") if maj else "?", "à faire" if du else "à jour"), file=sys.stderr)
    print("oui" if du else "non")


if __name__ == "__main__":
    main()
