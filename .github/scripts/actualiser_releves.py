#!/usr/bin/env python3
"""Actualise les relevés intégrés (« relevés de secours ») des pages de l'appli HYDRAULNE.

Lancé chaque jour par le workflow GitHub « Actualisation des relevés » (.github/workflows/).
Les pages chargent de toute façon les données récentes à l'ouverture ; ces relevés intégrés
servent à l'affichage immédiat et de secours si une source ne répond pas.

Sources (sans clé) :
  - Météo-France, fichier quotidien du Finistère (station 29263002 ST-SEGAL S A) : pluie RR, température TNTXM ;
  - Météo-France, même fichier, station 29249002 (Saint-Goazec) : pluie RR de la page Spézet ;
  - Hub'Eau, piézomètres de Kergadalen 03103X0047/PZ (Saint-Ségal) et du Fell 03113X0031/F (Spézet) :
    niveau de la nappe (m NGF), série journalière complétée, en cas de retard de publication, par la
    moyenne journalière des mesures horaires.

Seules les constantes de données sont réécrites (SNAP, SNAP_RR, SNAP_TT et, si Météo-France
renomme son fichier en début d'année, MF_URL). Une série n'est jamais raccourcie : en cas de
doute ou de source injoignable, la page reste telle quelle.

Usage : python3 actualiser_releves.py <dossier de l'appli>
"""
import csv, datetime as dt, gzip, io, json, re, sys, time, urllib.request
from zoneinfo import ZoneInfo

STATION = "29263002"
STATION_SPEZET = "29249002"      # Saint-Goazec : pluie de la page « Pluviométrie et nappe à Spézet »
BSS = "03103X0047/PZ"
BSS_SPEZET = "03113X0031/F"
S3 = "https://meteofrance.s3.sbg.io.cloud.ovh.net"
PREFIXE = "data/synchro_ftp/BASE/QUOT/Q_29_latest"
FICHIER_MF = re.compile(r"data/synchro_ftp/BASE/QUOT/Q_29_latest-(\d{4})-(\d{4})_RR-T-Vent\.csv\.gz")
HUBEAU = "https://hubeau.eaufrance.fr/api/v1/niveaux_nappes/chroniques"
HUBEAU_TR = "https://hubeau.eaufrance.fr/api/v1/niveaux_nappes/chroniques_tr"
# Graphiques annuels de nappe (Saint-Ségal, Spézet, SS-SP) : chaque année depuis 2026 reste affichée
# (2026 en bleu, 2027 en rouge, superposées) ; les relevés intégrés sont donc conservés depuis cette date.
ANNEE_DEBUT = "2026"
UA = {"User-Agent": "antreizh-hydraulne/1.0 (+https://appli.antreizh.fr)"}

journal = []
def log(msg):
    journal.append(msg); print(msg, flush=True)


def lire_url(url, essais=3):
    for i in range(essais):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except Exception as e:
            if i == essais - 1:
                raise
            log(f"  nouvel essai ({e})"); time.sleep(10)


def jour(s):
    return dt.date.fromisoformat(s)


def fmt(v):
    """Comme String(+v) en JavaScript : 0.2, 12, -1.4."""
    v = float(v)
    if v == 0:
        return "0"
    return str(int(v)) if v.is_integer() else repr(round(v, 4))


# ---------------------------------------------------------------- Météo-France
def meteo_france():
    """→ (url du fichier, {date: (RR, TNTXM)}) pour la station de Saint-Ségal, {date: RR} pour celle de
    Saint-Goazec (Spézet), valeurs en texte ('' si absente)."""
    xml = lire_url(f"{S3}/?list-type=2&prefix={PREFIXE}").decode("utf-8", "replace")
    cles = sorted(set(m.group(0) for m in FICHIER_MF.finditer(xml)), key=lambda k: FICHIER_MF.search(k).group(2))
    if not cles:
        raise RuntimeError("fichier quotidien Météo-France introuvable dans la liste")
    url = f"{S3}/{cles[-1]}"
    texte = gzip.decompress(lire_url(url)).decode("utf-8", "replace")
    lignes = csv.reader(io.StringIO(texte), delimiter=";")
    tete = [h.strip() for h in next(lignes)]
    iP, iD, iR, iT = tete.index("NUM_POSTE"), tete.index("AAAAMMJJ"), tete.index("RR"), tete.index("TNTXM")
    vals, spezet = {}, {}
    for c in lignes:
        if len(c) <= iT:
            continue
        poste = c[iP].strip()
        if poste == STATION:
            d = c[iD].strip(); d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
            vals[d] = (c[iR].strip(), c[iT].strip())
        elif poste == STATION_SPEZET:
            d = c[iD].strip(); d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
            spezet[d] = c[iR].strip()
    if not vals:
        raise RuntimeError("station 29263002 absente du fichier Météo-France")
    log(f"Météo-France : {url.rsplit('/', 1)[1]}, {len(vals)} jours, dernier {max(vals)}")
    log(f"  Saint-Goazec ({STATION_SPEZET}) : {len(spezet)} jours" + (f", dernier {max(spezet)}" if spezet else ""))
    return url, vals, spezet


# ---------------------------------------------------------------- Hub'Eau
def moyennes_tr(mesures, apres, aujourd_hui, minimum=12):
    """Mesures horaires [(horodatage ISO UTC, niveau)] → moyenne par jour (heure de Paris),
    pour les jours complets après `apres` et avant `aujourd_hui` (au moins `minimum` mesures)."""
    jours = {}
    for h, v in mesures:
        try:
            t = dt.datetime.fromisoformat(h.replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Paris"))
        except ValueError:
            continue
        j = t.date().isoformat()
        if apres < j < aujourd_hui:
            jours.setdefault(j, []).append(float(v))
    return {j: round(sum(l) / len(l), 2) for j, l in jours.items() if len(l) >= minimum}


_hubeau_cache = {}


def hubeau(depuis, bss=BSS):
    """Niveau journalier de la nappe depuis `depuis` ; un seul appel par piézomètre et par date de départ."""
    if (depuis, bss) not in _hubeau_cache:
        _hubeau_cache[(depuis, bss)] = _hubeau(depuis, bss)
    return dict(_hubeau_cache[(depuis, bss)])


def _hubeau(depuis, bss):
    url = f"{HUBEAU}?code_bss={bss}&date_debut_mesure={depuis}&fields=date_mesure,niveau_nappe_eau&size=20000"
    data = json.loads(lire_url(url)).get("data") or []
    vals = {d["date_mesure"][:10]: float(d["niveau_nappe_eau"]) for d in data
            if d.get("date_mesure") and d.get("niveau_nappe_eau") is not None}
    if not vals:
        raise RuntimeError(f"aucune mesure Hub'Eau ({bss})")
    log(f"Hub'Eau {bss} depuis {depuis} : {len(vals)} jours, dernier {max(vals)}")
    # La série journalière (reprise d'ADES) est parfois publiée avec plusieurs jours de retard.
    # Les jours manquants sont complétés par la moyenne des mesures horaires (« temps réel ») ;
    # la valeur journalière les remplace dès qu'elle est publiée.
    try:
        dernier = max(vals)
        aujourd_hui = dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()
        url = f"{HUBEAU_TR}?code_bss={bss}&date_debut_mesure={dernier}&fields=date_mesure,niveau_eau_ngf&size=20000&sort=asc"
        tr = json.loads(lire_url(url)).get("data") or []
        complement = moyennes_tr([(d["date_mesure"], d["niveau_eau_ngf"]) for d in tr
                                  if d.get("date_mesure") and d.get("niveau_eau_ngf") is not None], dernier, aujourd_hui)
        if complement:
            vals.update(complement)
            log(f"  complété par les mesures horaires : {len(complement)} jours, jusqu'au {max(complement)}")
    except Exception as e:
        log(f"  mesures horaires Hub'Eau indisponibles ({e})")
    return vals


# ---------------------------------------------------------------- outils sur les pages
def constante(t, nom):
    m = re.search(r"^const " + nom + r" = (.*);$", t, re.M)
    return m.group(1) if m else None


def remplacer(t, nom, valeur):
    return re.sub(r"^const " + nom + r" = .*;$", lambda m: f"const {nom} = {valeur};", t, count=1, flags=re.M)


def serie_texte(t, nom):
    """Constante '…' de valeurs quotidiennes séparées par des virgules → {date: texte}."""
    debut = jour(constante(t, "SNAP_START").strip("'\""))
    vals = constante(t, nom).strip("'").split(",")
    return {(debut + dt.timedelta(days=i)).isoformat(): v for i, v in enumerate(vals)}


def texte_serie(debut, d):
    fin = jour(max(k for k, v in d.items() if v != ""))
    n = (fin - debut).days + 1
    return "'" + ",".join(d.get((debut + dt.timedelta(days=i)).isoformat(), "") for i in range(n)) + "'"


def fusion(ancien, nouveau):
    """Les valeurs nouvelles remplacent les anciennes ; une valeur vide n'efface rien."""
    d = dict(ancien)
    for k, v in nouveau.items():
        if v != "":
            d[k] = v
    return d


def controle(ancien, nouveau, nom):
    """Refuse une série qui perdrait des jours renseignés."""
    perdus = [k for k, v in ancien.items() if v not in ("", None) and nouveau.get(k) in ("", None)]
    if perdus:
        raise RuntimeError(f"{nom} : {len(perdus)} jours perdus, page laissée telle quelle")


def depuis_nappe(ancien, annee):
    """Début de la lecture Hub'Eau : 1er janvier de l'année en cours, ou 30 jours avant la dernière valeur
    connue si c'est plus tôt (début janvier : reprend les jours de décembre publiés en retard)."""
    d = f"{annee}-01-01"
    if ancien:
        d = min(d, (jour(max(ancien)) - dt.timedelta(days=30)).isoformat())
    return d


# ---------------------------------------------------------------- pages
def page_meteo(t, mf_url, mf, col_snap=None):
    """Pages Pluie et température / Pluviométrie / Température (relevés depuis le 1er janvier 2024).
    col_snap : colonne de la constante SNAP des pages à une seule série (0 = pluie, 1 = température)."""
    debut = jour(constante(t, "SNAP_START").strip("'"))
    for nom, col in (("SNAP_RR", 0), ("SNAP_TT", 1), ("SNAP", col_snap)):
        if constante(t, nom) is None:
            continue
        ancien = serie_texte(t, nom)
        neuf = fusion(ancien, {k: fmt(v[col]) if v[col] != "" else "" for k, v in mf.items()})
        controle(ancien, neuf, nom)
        t = remplacer(t, nom, texte_serie(debut, neuf))
    if constante(t, "MF_URL") is not None and constante(t, "MF_URL").strip("'") != mf_url:
        log(f"  nouvelle adresse Météo-France : {mf_url}")
        t = remplacer(t, "MF_URL", f"'{mf_url}'")
    return t


def page_nappe_30(t):
    debut = jour(constante(t, "SNAP_START").strip("'"))
    vals = json.loads(constante(t, "SNAP"))
    ancien = {(debut + dt.timedelta(days=i)).isoformat(): v for i, v in enumerate(vals)}
    dernier = max(k for k, v in ancien.items() if v is not None)
    neuf = dict(ancien); neuf.update(hubeau((jour(dernier) - dt.timedelta(days=30)).isoformat()))
    controle(ancien, neuf, "nappe 30 jours")
    fin = jour(max(neuf))
    liste = [neuf.get((debut + dt.timedelta(days=i)).isoformat()) for i in range((fin - debut).days + 1)]
    return remplacer(t, "SNAP", "[" + ",".join("null" if v is None else fmt(v) for v in liste) + "]")


def page_graphique(t, mf, annee):
    snap = json.loads(constante(t, "SNAP"))
    piezo = {d: v for d, v in snap["piezo"] if d >= ANNEE_DEBUT}
    pluie = {d: v for d, v in snap["pluie"] if d >= ANNEE_DEBUT}
    piezo2 = dict(piezo); piezo2.update(hubeau(depuis_nappe(piezo, annee)))
    pluie2 = dict(pluie); pluie2.update({k: float(v[0]) for k, v in mf.items() if k >= ANNEE_DEBUT and v[0] != ""})
    controle(piezo, piezo2, "graphique, nappe"); controle(pluie, pluie2, "graphique, pluie")
    snap["piezo"] = [[d, round(piezo2[d], 2)] for d in sorted(piezo2)]
    snap["pluie"] = [[d, round(pluie2[d], 1)] for d in sorted(pluie2)]
    return remplacer(t, "SNAP", json.dumps(snap, ensure_ascii=False, separators=(",", ":")))


def page_nappes_ss_sp(t, annee):
    """Page « Nappes SS-SP relatif » : niveaux journaliers des deux piézomètres (la climatologie ne change pas)."""
    snap = json.loads(constante(t, "SNAP"))
    for cle, bss in (("ss", BSS), ("sp", BSS_SPEZET)):
        ancien = {d: v for d, v in snap[cle]["niv"]}
        neuf = dict(ancien); neuf.update(hubeau(depuis_nappe(ancien, annee), bss))
        controle(ancien, neuf, f"nappes SS-SP, {cle}")
        snap[cle]["niv"] = [[d, round(neuf[d], 2)] for d in sorted(neuf)]
    return remplacer(t, "SNAP", json.dumps(snap, ensure_ascii=False, separators=(",", ":")))


def page_spezet(t, spezet, annee):
    """Page « Pluviométrie et nappe à Spézet » : nappe du Fell (Hub'Eau) et pluie de Saint-Goazec (Météo-France).
    La pluie n'est actualisée que si le fichier Météo-France a pu être lu."""
    snap = json.loads(constante(t, "SNAP"))
    piezo = {d: v for d, v in snap["piezo"]}
    piezo2 = dict(piezo); piezo2.update(hubeau(depuis_nappe(piezo, annee), BSS_SPEZET))
    controle(piezo, piezo2, "Spézet, nappe")
    snap["piezo"] = [[d, round(piezo2[d], 2)] for d in sorted(piezo2)]
    if spezet:
        pluie = {d: v for d, v in snap["pluie"]}
        pluie2 = dict(pluie); pluie2.update({k: float(v) for k, v in spezet.items() if k >= ANNEE_DEBUT and v != ""})
        controle(pluie, pluie2, "Spézet, pluie")
        snap["pluie"] = [[d, round(pluie2[d], 1)] for d in sorted(pluie2)]
    else:
        log("  Spézet : pluie non actualisée (fichier Météo-France injoignable ou station absente)")
    return remplacer(t, "SNAP", json.dumps(snap, ensure_ascii=False, separators=(",", ":")))


def main(base):
    import os
    annee = str(dt.datetime.now(ZoneInfo("Europe/Paris")).year)
    try:
        mf_url, mf, mf_spezet = meteo_france()
    except Exception as e:
        log(f"Météo-France injoignable : {e}"); mf_url, mf, mf_spezet = None, None, None
    pages = {
        "meteo-pluie-temperature.html": lambda t: page_meteo(t, mf_url, mf) if mf else None,
        "meteo-pluviometrie.html": lambda t: page_meteo(t, mf_url, mf, 0) if mf else None,
        "meteo-temperature.html": lambda t: page_meteo(t, mf_url, mf, 1) if mf else None,
        "meteo-nappe-30-jours.html": page_nappe_30,
        "meteo-graphique-nappe-pluie.html": lambda t: page_graphique(t, mf, annee) if mf else None,
        "meteo-nappes-ss-sp.html": lambda t: page_nappes_ss_sp(t, annee),
        "meteo-spezet-nappe-pluie.html": lambda t: page_spezet(t, mf_spezet, annee),
    }
    modifiees, erreurs = [], 0
    for nom, maj in pages.items():
        p = os.path.join(base, nom)
        t = open(p, encoding="utf-8").read()
        try:
            n = maj(t)
        except Exception as e:
            log(f"{nom} : non actualisée ({e})"); erreurs += 1; continue
        if n is None:
            log(f"{nom} : non actualisée (source injoignable)"); erreurs += 1
        elif n != t:
            open(p, "w", encoding="utf-8").write(n); modifiees.append(nom); log(f"{nom} : actualisée")
        else:
            log(f"{nom} : déjà à jour")
    print(f"::notice::{len(modifiees)} page(s) actualisée(s), {erreurs} non actualisée(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
