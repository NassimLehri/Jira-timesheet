"""Vue « Ma semaine » : où sont passés les jours d'une personne. Lecture seule, rien n'est archivé.

Les attributions suivent exactement les règles du rapport (calcul.calculer_semaine), à une exception près : un ticket en cours pendant
la semaine est montré même si personne ne l'a modifié depuis plus de 14 jours. La vue y ajoute les jours, et distingue le temps où le ticket était en cours dans Jira de celui où il était seulement attribué.
"""
from datetime import datetime, time, timedelta

from . import calcul
from .calendrier import FERMETURE, OUVERTURE, debut, duree, feries, normaliser, ouvre, temps_ouvre
from .jira import ErreurJira

JOURS = ("lun.", "mar.", "mer.", "jeu.", "ven.")


def categories(client):
    """{identifiant de statut: 'new' | 'indeterminate' | 'done'}, vide si Jira ne le donne pas."""
    try:
        return {str(s["id"]): s["statusCategory"]["key"] for s in client.get("status") if s.get("statusCategory")}
    except (ErreurJira, KeyError, TypeError):
        return {}


def lire(client, projet, champs, seuil, qui="currentUser()", depuis=None):
    """Tickets du projet modifiés depuis le seuil et attribués, un jour ou l'autre, à la personne (None : tous).

    depuis : (ancien seuil, minutes écoulées) d'une lecture précédente ; seul ce qui lui manque est alors demandé.
    """
    periode = f'updated >= "{seuil:%Y-%m-%d %H:%M}"'
    if depuis:
        ancien, minutes = depuis
        periode = (f'({periode} AND updated < "{ancien:%Y-%m-%d %H:%M}" OR ' if seuil < ancien else "(") + f'updated >= "-{minutes}m")'
    base = f'project = "{projet}" AND '
    # Un ticket en cours et jamais retouché depuis n'a pas de modification récente : il est demandé à part, une seule fois.
    oublies = "" if depuis else f' OR (assignee {"= " + qui if qui else "is not EMPTY"} AND statusCategory = "In Progress")'
    demandes = ["summary", "issuetype", "created", "updated", "status", "resolution", "assignee", "parent",
                *filter(None, (champs["epic"], champs["sprint"]))]
    # De la recherche la plus précise à la plus large, si cette instance en refuse une ; le tri final est fait ici.
    essais = [f"({periode}{oublies}) AND assignee WAS {qui}", f"{periode} AND assignee WAS {qui}"] if qui else [f"({periode}{oublies})"]
    for clause in dict.fromkeys([*essais, periode]):
        try:
            return client.chercher(base + clause + " ORDER BY key ASC", demandes, historique=True)
        except ErreurJira as e:
            if "400" not in str(e) or clause == periode:
                raise


class Epics:
    """Epics et parents déjà lus : ils ne sont pas redemandés à chaque changement de semaine."""

    def __init__(self, client):
        self.client, self.lus = client, {}

    def par_cles(self, projet, cles, champs):
        genre, cles = tuple(champs), set(cles)
        manquants = {c for c in cles if (c, genre) not in self.lus}
        if manquants:
            trouves = self.client.par_cles(projet, manquants, champs)
            self.lus.update({(c, genre): trouves.get(c) for c in manquants})
        return {c: self.lus[c, genre] for c in cles if self.lus[c, genre]}


def personnes(bruts, seuil):
    """{identifiant: nom} des personnes à qui un ticket lu a été attribué depuis le seuil."""
    alias = calcul.alias_personnes(bruts)
    return {s.id: s.nom or s.id for b in bruts for s in
            calcul.lire_ticket(b, {"epic": None, "sprint": None}, alias).attributions if s.id and s.fin > seuil}


def reattribues(client, projet, depuis):
    """Tickets réattribués depuis cette date : leur attribution actuelle ne montre plus toutes les personnes concernées."""
    try:
        bruts, _ = client.chercher(f'project = "{projet}" AND assignee CHANGED AFTER "{depuis - timedelta(1):%Y-%m-%d %H:%M}" ORDER BY key ASC',
                                   ["assignee"], historique=True)
    except ErreurJira as e:
        if "400" not in str(e):
            raise
        # Recherche dans l'historique refusée par cette instance : tous les tickets modifiés depuis.
        bruts, _ = client.chercher(f'project = "{projet}" AND updated >= "{depuis - timedelta(1):%Y-%m-%d %H:%M}" ORDER BY key ASC',
                                   ["assignee"], historique=True)
    return bruts


def anciens(bruts, depuis, logins):
    """{identifiant: nom} des personnes que ces tickets ont eues à partir de cette date."""
    alias = {**{login: cle for cle, login in logins.items()}, **calcul.alias_personnes(bruts)}
    return {alias.get(i, i): nom or i for b in bruts for h in (b.get("changelog") or {}).get("histories", [])
            if calcul.lire_date_jira(h["created"]) > depuis for x in h.get("items", []) if x.get("field") == "assignee"
            for i, nom in ((x.get("from"), x.get("fromString")), (x.get("to"), x.get("toString"))) if i}


def _fusionner(intervalles):
    res = []
    for a, b in sorted(intervalles):
        if res and a <= res[-1][1]:
            res[-1] = res[-1][0], max(b, res[-1][1])
        else:
            res.append((a, b))
    return res


def _blocs(intervalles, statut, actif, jours):
    """Morceaux visibles, un par jour ouvré ; de et a sont des fractions de la journée 09:00-17:00."""
    res, longueur = [], (datetime.combine(jours[0]["date"], FERMETURE) - datetime.combine(jours[0]["date"], OUVERTURE)).total_seconds()
    for n, j in enumerate(jours):
        if j["etat"] in ("ferie", "absent"):
            continue
        d, f = datetime.combine(j["date"], OUVERTURE), datetime.combine(j["date"], FERMETURE)
        for a, b in calcul._croiser(intervalles, d, f):
            res.append({"jour": n, "de": round((a - d).total_seconds() / longueur, 4), "a": round((b - d).total_seconds() / longueur, 4),
                        "statut": statut, "actif": actif, "heures": f"{a:%H:%M} à {b:%H:%M}"})
    return res


def vue(client, projet, compte, lundi, maintenant, bruts, complet, champs, cats, presences=None, exclusions="", epics_lus=None):
    fin = debut(lundi + timedelta(7))
    arret = min(maintenant, fin)
    alias = calcul.alias_personnes(bruts)
    tickets = [calcul.lire_ticket(b, champs, alias) for b in bruts if not calcul.est_epic(b)]
    ids = {alias.get(i, i) for i in compte["ids"]}

    def en_cours_cette_semaine(t):
        return any(calcul._croiser([(max(s.debut, a.debut), min(s.fin, a.fin))], debut(lundi), arret)
                   for s in t.statuts if cats.get(s.id) == "indeterminate" for a in t.attributions if a.id in ids)
    lignes, notes = calcul.calculer_semaine(tickets, lundi, arret, calcul.Exclusions(exclusions), presences, ids, en_cours_cette_semaine)
    for l in lignes:
        if l.ticket.maj < arret - calcul.FENETRE:
            l.alertes.append("En cours, mais plus modifié dans Jira depuis plus de 14 jours : le rapport du mois ne le compte pas")
    calcul.rattacher_epics(lignes, epics_lus or client, projet, champs)

    dates = [lundi + timedelta(i) for i in range(5)]
    absences, remarques = presences.etats(compte["nom"], [d for d in dates if ouvre(d)]) if presences else ({}, [])
    # Un jour à venir n'est pas encore renseigné : ce n'est pas une anomalie.
    remarques = [r for r in remarques if "absent(e) de la grille" in r] if lundi + timedelta(5) > maintenant.date() else remarques
    jours = []
    for n, d in enumerate(dates):
        nom_ferie = {**feries(d.year)}.get(d)
        etat = "ferie" if nom_ferie else absences.get(d) or ("futur" if debut(d) > maintenant else "")
        jours.append({"date": d, "nom": f"{JOURS[n]} {d.day}", "etat": etat, "aujourdhui": d == maintenant.date(),
                      "libelle": nom_ferie or {"absent": "Absence", "demi": "Demi-journée"}.get(etat, "")})

    epics = {}
    for l in lignes:
        t, blocs, actifs = l.ticket, [], []
        for s in t.statuts:
            morceaux = [m for a, b in l.intervalles for m in calcul._croiser([(a, b)], s.debut, s.fin)]
            actif = cats.get(s.id) == "indeterminate" if cats else None
            if actif:
                actifs += morceaux
            blocs += _blocs(morceaux, s.nom, actif, jours)
        courant = next((s for s in t.statuts if s.debut < arret <= s.fin), t.statuts[-1])
        en_cours = temps_ouvre(actifs, absences)
        e = epics.setdefault(l.epic, {"nom": l.epic, "version": l.version, "tickets": [], "actifs": [], "tout": []})
        e["actifs"] += actifs
        e["tout"] += l.intervalles
        e["tickets"].append({
            "cle": t.cle, "titre": t.titre, "type": t.type, "url": f"{client.url}/browse/{t.cle}", "sprints": t.sprints,
            "statut": courant.nom, "blocs": sorted(blocs, key=lambda b: (b["jour"], b["de"])),
            "attribue": duree(l.mini, l.maxi), "encours": duree(*en_cours) if cats else None, "poids": [en_cours[1], l.maxi],
            "transitions": [{"quand": f"{JOURS[x.weekday()] if x.weekday() < 5 else ('sam.', 'dim.')[x.weekday() - 5]} {x.day}, {x:%H:%M}",
                             "de": a, "vers": b} for x, a, b in l.transitions],
            "alertes": l.alertes})
    res = []
    for e in epics.values():
        # Les tickets d'un Epic peuvent se chevaucher : leurs périodes sont réunies, pas additionnées.
        actifs, periodes = (_fusionner(e.pop(k)) for k in ("actifs", "tout"))
        en_cours, tout = temps_ouvre(actifs, absences), temps_ouvre(periodes, absences)
        # Barre de l'Epic replié : tout le temps attribué, puis par-dessus celui en cours.
        e["blocs"] = _blocs(periodes, "à son nom", False if cats else None, jours) + _blocs(actifs, "en cours", True, jours)
        e["tickets"].sort(key=lambda t: ([-p for p in t["poids"]], calcul.ordre_cle(t["cle"])))
        res.append({**e, "encours": duree(*en_cours) if cats else None, "attribue": duree(*tout), "poids": [en_cours[1], tout[1]]})
    res.sort(key=lambda e: ([-p for p in e["poids"]], normaliser(e["nom"])))
    if not complet:
        remarques.append("Jira a renvoyé moins de tickets qu'annoncé : la semaine peut être incomplète")
    return {"lundi": lundi.isoformat(), "jours": [{**j, "date": j["date"].isoformat()} for j in jours], "epics": res,
            "categories": bool(cats), "conges": bool(presences), "remarques": remarques, "sans_temps": notes["sans_temps"],
            "lu": f"{maintenant:%H:%M}"}
