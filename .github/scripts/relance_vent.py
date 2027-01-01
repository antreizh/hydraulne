#!/usr/bin/env python3
"""Relais de la collecte du widget Vent & Pression (antreizh.fr), ajouté le 01/01/2027.

La collecte (dépôt antreizh-meteo, appel de https://www.antreizh.fr/widgets/vent/wind-data.php) est programmée toutes
les 10 min, mais GitHub n'en exécute que 1 à 6 par jour (décembre 2026), et aucune le 01/01/2027 au matin.
Les workflows horaires de ce dépôt appellent donc aussi wind-data.php quand l'instantané publié
(wind-snapshot.json, champ published_at) a plus de 20 minutes. Chaque appel relit 48 h de mesures Météo-France :
un passage manqué ne crée pas de trou, seulement du retard. Aucun identifiant n'est nécessaire ni stocké ici.
"""
import datetime as dt
import json
import sys
import time
import urllib.request

BASE = "https://www.antreizh.fr/widgets/vent/"
AGE_MAX = 20                                            # minutes
UA = {"User-Agent": "Antreizh-GitHub-Actions/1.0 (relais hydraulne)", "Accept": "application/json"}


def age_minutes():
    req = urllib.request.Request(BASE + "wind-snapshot.json?verif=%d" % time.time(), headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        j = json.load(r)
    t = dt.datetime.fromisoformat(j["published_at"].replace("Z", "+00:00"))
    return (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 60


def main():
    try:
        age = age_minutes()
        print("Instantané du vent : %.0f min" % age)
    except Exception as e:
        print("Instantané du vent illisible (%s) : collecte relancée" % e)
        age = None
    if age is not None and age <= AGE_MAX:
        print("À jour : rien à faire.")
        return
    try:
        req = urllib.request.Request(BASE + "wind-data.php", headers=UA)
        with urllib.request.urlopen(req, timeout=110) as r:
            r.read()
            print("wind-data.php : HTTP %d" % r.status)
        print("Instantané du vent après collecte : %.0f min" % age_minutes())
    except Exception as e:
        print("::warning::Relais de la collecte du vent en échec : %s" % e)


if __name__ == "__main__":
    main()
    sys.exit(0)
