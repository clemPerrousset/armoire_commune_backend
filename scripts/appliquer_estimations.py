#!/usr/bin/env python3
"""Applique les estimations prix neuf / CO2 du catalogue (objets_estimations.json) aux objets du serveur.

Principe : liste les objets du serveur (POST /admin/objets/super-search), rapproche chacun d'une
ligne du fichier d'estimations par son nom (comparaison floue, sans accents ni casse), puis met à
jour l'objet (POST /admin/objets/super-update) avec prix_neuf, co2_kg et estimation_source="estime".

Par défaut : simulation (aucune écriture) qui affiche les rapprochements, les objets sans
correspondance et les correspondances douteuses. Ajouter --apply pour écrire.
Les objets déjà renseignés à la main (estimation_source = "manuel") ne sont jamais écrasés,
sauf avec --force.

Usage :
    SUPER=... python scripts/appliquer_estimations.py                       # simulation
    SUPER=... python scripts/appliquer_estimations.py --apply               # écriture
    SUPER=... API_URL=http://127.0.0.1 python scripts/appliquer_estimations.py --apply

Idempotent : on peut le relancer (par exemple après avoir corrigé le JSON) sans risque.
"""
import argparse
import difflib
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.request

API_URL = os.getenv("API_URL", "http://51.83.99.103").rstrip("/")
FICHIER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "objets_estimations.json")
SEUIL_AUTO = 0.82     # en dessous : correspondance douteuse, signalée et non appliquée (sauf --accept-doubtful)
SEUIL_MIN = 0.55      # en dessous : considérée sans correspondance


def normaliser(texte: str) -> str:
    texte = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", texte.lower()).strip()


def score(a: str, b: str) -> float:
    na, nb = normaliser(a), normaliser(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    # Un nom contenu dans l'autre (« Perceuse Bosch GSR » vs « Perceuse-visseuse Bosch GSR 18V-55 ») est un bon signe
    if na in nb or nb in na:
        ratio = max(ratio, 0.85)
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / len(ta | tb)
    return max(ratio, jaccard)


def appel(chemin: str, corps: dict):
    requete = urllib.request.Request(
        f"{API_URL}{chemin}", data=json.dumps(corps).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(requete, timeout=30) as reponse:
            return json.load(reponse)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        sys.exit(f"Erreur {e.code} sur {chemin} : {detail}")
    except urllib.error.URLError as e:
        sys.exit(f"Serveur injoignable ({API_URL}) : {e.reason}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="écrit réellement (sinon simulation)")
    parser.add_argument("--force", action="store_true", help="écrase aussi les valeurs saisies à la main")
    parser.add_argument("--accept-doubtful", action="store_true", help="applique aussi les correspondances douteuses")
    args = parser.parse_args()

    mot_de_passe = os.getenv("SUPER")
    if not mot_de_passe:
        sys.exit("Définir la variable d'environnement SUPER (mot de passe super-utilisateur).")

    with open(FICHIER, encoding="utf-8") as f:
        estimations = json.load(f)
    objets = appel("/admin/objets/super-search", {"password": mot_de_passe})
    print(f"{len(objets)} objets sur le serveur, {len(estimations)} estimations dans le fichier ({API_URL})\n")

    a_ecrire, douteux, sans_match, proteges = [], [], [], []
    utilises = set()
    for objet in objets:
        classement = sorted(estimations, key=lambda e: score(objet["nom"], e["nom"]), reverse=True)
        meilleur = classement[0]
        s = score(objet["nom"], meilleur["nom"])
        # Deux lignes quasi à égalité (« Tente 2 places » / « Tente 3 places », gants taille 8 / 9…) :
        # on ne devine pas, la correspondance est signalée comme douteuse.
        ambigu = s < 1.0 and len(classement) > 1 and s - score(objet["nom"], classement[1]["nom"]) < 0.03
        if ambigu:
            s = min(s, SEUIL_AUTO - 0.01)
        if s < SEUIL_MIN:
            sans_match.append(objet)
            continue
        if objet.get("estimation_source") == "manuel" and not args.force:
            proteges.append(objet)
            continue
        entree = (objet, meilleur, s)
        if s < SEUIL_AUTO and not args.accept_doubtful:
            douteux.append(entree)
        else:
            a_ecrire.append(entree)
            utilises.add(meilleur["nom"])

    for objet, est, s in a_ecrire:
        print(f"OK     {s:.2f}  [{objet['id']}] {objet['nom']}  <-  {est['nom']}  "
              f"({est['prix_neuf']} €, {est['co2_kg']} kg)")
    for objet, est, s in douteux:
        print(f"DOUTE  {s:.2f}  [{objet['id']}] {objet['nom']}  <?  {est['nom']}  (non appliqué)")
    for objet in sans_match:
        print(f"AUCUNE correspondance : [{objet['id']}] {objet['nom']}")
    for objet in proteges:
        print(f"MANUEL (conservé)     : [{objet['id']}] {objet['nom']}")
    inutilises = [e["nom"] for e in estimations if e["nom"] not in utilises]
    if inutilises:
        print(f"\n{len(inutilises)} estimations du fichier non utilisées (objet absent du serveur ou douteux) :")
        for nom in inutilises:
            print(f"  - {nom}")

    print(f"\nRésumé : {len(a_ecrire)} à écrire, {len(douteux)} douteux, {len(sans_match)} sans correspondance, "
          f"{len(proteges)} protégés (manuel).")
    if not args.apply:
        print("Simulation : rien n'a été écrit. Relancer avec --apply pour appliquer.")
        return

    for objet, est, _ in a_ecrire:
        appel("/admin/objets/super-update", {
            "password": mot_de_passe, "id": objet["id"],
            "prix_neuf": est["prix_neuf"], "co2_kg": est["co2_kg"], "estimation_source": "estime",
        })
    print(f"{len(a_ecrire)} objets mis à jour.")


if __name__ == "__main__":
    main()
