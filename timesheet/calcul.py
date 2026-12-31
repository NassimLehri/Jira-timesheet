"""Reconstitution des attributions et des statuts, puis lignes d'une semaine."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .calendrier import (debut, lire_date_jira, normaliser, ouvre, temps_ouvre, temps_par_demi_journee)
from .jira import historique_tronque, noms_sprints, texte_champ

FENETRE = timedelta(days=14)
# Exclus de la sélection s'ils y sont depuis avant le seuil des 14 jours.
APPROUVE = "approuve"
STATUTS_EXCLUS = {APPROUVE, "done", "ferme", "termine"}
# Fin de vie du ticket, en plus du champ « résolution » et de la catégorie « Terminé » de Jira (voir termine).
STATUTS_CLOS = {"done", "ferme", "termine", "closed", "canceled", "cancelled"}
DORMANT = "En cours, mais aucun changement dans l'historique depuis plus de 14 jours"
TYPES_EPIC = {"epic", "epopee"}
FIN = datetime.max


@dataclass
class Segment:
    debut: datetime
    fin: datetime
    id: str
    nom: str


@dataclass
class Ticket:
    cle: str
    titre: str
    type: str
    icone: str
    cree: datetime
    maj: datetime
    sprints: list
    parent: str
    epic: str
    attributions: list
    statuts: list
    resolutions: list
    evenements: list
    anomalies: list
    tronque: bool

    def ouvert(self, cats=None):
        """Périodes non résolues, réouvertures comprises."""
        clos = [s for s in self.resolutions if s.id] + \
               [s for s in self.statuts if termine(s, cats)]
        periodes = [(self.cree, FIN)]
        for c in clos:
            periodes = [(a, b) for d, f in periodes
                        for a, b in ((d, min(f, c.debut)), (max(d, c.fin), f)) if a < b]
        return periodes


@dataclass
class Ligne:
    personne: str
    ticket: Ticket
    epic: str = ""
    version: str = ""
    mini: float = 0
    maxi: float = 0
    intervalles: list = field(default_factory=list)
    statuts: list = field(default_factory=list)       # [(nom, secondes)]
    transitions: list = field(default_factory=list)   # [(instant, de, vers)]
    alertes: list = field(default_factory=list)


def _croiser(intervalles, d, f):
    return [(max(a, d), min(b, f)) for a, b in intervalles if max(a, d) < min(b, f)]


def _chronologie(histoires, champ, cree, courant_id, courant_nom, alias, anomalies):
    """Suite des valeurs d'un champ depuis la création, à partir du journal."""
    def ident(i):
        return alias.get(i, i) if i else ""

    res, precedent, precedent_nom, depuis = [], None, "", cree
    for t, item in histoires:
        if item.get("field") != champ:
            continue
        de, de_nom = ident(item.get("from")), item.get("fromString") or ""
        if precedent is not None and de != precedent and normaliser(de_nom) != normaliser(precedent_nom):
            anomalies.append(f"journal incohérent sur « {champ} » le {t:%d/%m/%Y à %H:%M}")
        if t > depuis:
            res.append(Segment(depuis, t, de, de_nom))
        precedent, precedent_nom, depuis = ident(item.get("to")), item.get("toString") or "", max(t, depuis)
    if precedent is None:
        precedent, precedent_nom = ident(courant_id), courant_nom
    elif precedent != ident(courant_id) and normaliser(precedent_nom) != normaliser(courant_nom):
        anomalies.append(f"dernière valeur de « {champ} » du journal différente de la valeur actuelle")
    res.append(Segment(depuis, FIN, precedent, precedent_nom))
    return res


def lire_ticket(brut, champs, alias):
    f = brut["fields"]
    cree = lire_date_jira(f["created"])
    histoires = sorted(((lire_date_jira(h["created"]), n, h) for n, h in
                        enumerate((brut.get("changelog") or {}).get("histories", []))), key=lambda x: x[0])
    items = [(t, i) for t, _, h in histoires for i in h.get("items", [])]
    anomalies = []
    qui, statut, reso = f.get("assignee") or {}, f.get("status") or {}, f.get("resolution") or {}

    def suite(champ, ident, nom):
        return _chronologie(items, champ, cree, ident, nom, alias, anomalies)

    return Ticket(
        cle=brut["key"], titre=" ".join((f.get("summary") or "").split()),
        type=f["issuetype"]["name"], icone=f["issuetype"].get("iconUrl") or "",
        cree=cree, maj=lire_date_jira(f["updated"]),
        sprints=noms_sprints(f.get(champs["sprint"])) if champs["sprint"] else [],
        parent=(f.get("parent") or {}).get("key", ""),
        epic=(f.get(champs["epic"]) or "") if champs["epic"] else "",
        attributions=suite("assignee", qui.get("key") or qui.get("name"), qui.get("displayName", "")),
        statuts=suite("status", str(statut.get("id", "")), statut.get("name", "")),
        resolutions=suite("resolution", str(reso.get("id", "")), reso.get("name", "")),
        evenements=[cree] + [t for t, _, _ in histoires],
        anomalies=anomalies, tronque=historique_tronque(brut))


def alias_personnes(bruts):
    """Certains journaux portent le « name » et d'autres la « key » d'un même compte."""
    res = {}
    for b in bruts:
        a = b["fields"].get("assignee") or {}
        if a.get("key") and a.get("name"):
            res[a["name"]] = a["key"]
    return res


def est_epic(brut):
    return normaliser(brut["fields"]["issuetype"]["name"]) in TYPES_EPIC


def termine(statut, cats=None):
    """Statut de fin de vie, par son nom ou sa catégorie « Terminé » dans Jira. Approuvé n'en est jamais un."""
    nom = normaliser(statut.nom)
    return nom in STATUTS_CLOS or (cats or {}).get(statut.id) == "done" and nom != APPROUVE


def selectionner(tickets, debut_semaine, reference, cats=None):
    """Tickets à compter, et clés de ceux qui ne le sont que parce qu'ils étaient en cours.

    Seul le journal décide, pas la date de mise à jour (un commentaire la change) : le résultat est le même quel que soit
    le jour du calcul. cats : {identifiant de statut: catégorie Jira}.
    """
    seuil, retenus, dormants = reference - FENETRE, [], set()
    for t in tickets:
        if t.cree >= reference:
            continue
        statut = next((s for s in t.statuts if s.debut <= reference < s.fin), None)
        if statut and statut.debut < seuil and (normaliser(statut.nom) in STATUTS_EXCLUS or termine(statut, cats)):
            continue
        if not any(seuil <= e <= reference for e in t.evenements):
            if not any((cats or {}).get(s.id) == "indeterminate" and s.debut < reference and s.fin > debut_semaine for s in t.statuts):
                continue
            dormants.add(t.cle)
        retenus.append(t)
    return retenus, dormants


class Exclusions:
    """Une ligne par exclusion : « nom ou identifiant » ou « nom ; AAAA-MM-JJ » (date de départ)."""

    def __init__(self, texte):
        self.regles = {}
        for ligne in texte.splitlines():
            nom, _, depuis = ligne.partition(";")
            if normaliser(nom):
                try:
                    d = datetime.strptime(depuis.strip(), "%Y-%m-%d") if depuis.strip() else datetime.min
                except ValueError:
                    raise ValueError(f"Exclusion « {ligne.strip()} » : date attendue au format AAAA-MM-JJ.")
                self.regles[normaliser(nom)] = (nom.strip(), d)

    def limite(self, segment):
        """Fin de prise en compte de la personne (FIN si elle n'est pas exclue)."""
        return min((d for n, (_, d) in self.regles.items()
                    if n in (normaliser(segment.id), normaliser(segment.nom))), default=FIN)

    def __str__(self):
        return ", ".join(n + (f" (à partir du {d:%d/%m/%Y})" if d > datetime.min else "")
                         for n, d in self.regles.values())


def calculer_semaine(tickets, lundi, arret, exclusions, presences=None, seulement=None, cats=None):
    """Renvoie (lignes, notes) pour la semaine, bornée à l'instant d'arrêt.

    seulement : identifiants du seul compte à retenir, ou None pour toute l'équipe. cats : voir selectionner.
    """
    d, f = debut(lundi), min(arret, debut(lundi + timedelta(7)))
    retenus, dormants = selectionner(tickets, d, f, cats)
    lignes, noms = {}, {}
    seul = min(seulement) if seulement else ""  # plusieurs identifiants, mais une seule personne
    for t in retenus:
        ouvert = _croiser(t.ouvert(cats), d, f)
        if not ouvert:
            continue
        for s in t.attributions:
            fin = min(s.fin, exclusions.limite(s))
            if not s.id or s.debut >= fin or (seulement and s.id not in seulement):
                continue
            morceaux = _croiser(ouvert, s.debut, fin)
            if morceaux:
                ident = seul or s.id
                noms[ident] = s.nom or noms.get(ident) or s.id
                lignes.setdefault((ident, t.cle), Ligne("", t)).intervalles += morceaux
    jours_ouvres = [j for j in (lundi + timedelta(i) for i in range(5)) if ouvre(j) and debut(j) < f]
    etats, notes_conges = {}, []
    if presences:
        for i in sorted({i for i, _ in lignes}, key=lambda i: normaliser(noms[i])):
            etats[i], n = presences.etats(noms[i], jours_ouvres)
            notes_conges += n
    # Deux comptes de même nom restent distincts ; le fichier de congés, lui, ne permet pas de les distinguer.
    communs = [normaliser(n) for n in noms.values()]
    affiches = {i: n if communs.count(normaliser(n)) == 1 else f"{n} ({i})" for i, n in noms.items()}
    if presences:
        notes_conges += [f"{n} : plusieurs comptes Jira portent ce nom, mêmes absences appliquées à chacun"
                         for n in sorted({noms[i] for i in noms if affiches[i] != noms[i]})]
    res, sans_temps = [], []
    for (ident, _), l in lignes.items():
        l.personne = affiches[ident]
        l.mini, l.maxi = temps_ouvre(l.intervalles, etats.get(ident))
        if l.maxi <= 0:
            sans_temps.append(f"{l.ticket.cle} ({l.personne})")
            continue
        t = l.ticket
        ouvert = _croiser(t.ouvert(cats), d, f)
        for s in t.statuts:
            p = _croiser(ouvert, s.debut, s.fin)
            if p:
                l.statuts.append((s.nom, temps_ouvre(p)[1]))
        l.transitions = [(b.debut, a.nom, b.nom) for a, b in zip(t.statuts, t.statuts[1:]) if d <= b.debut < f]
        if t.anomalies:
            l.alertes.append("Historique incohérent : " + " ; ".join(t.anomalies))
        if t.tronque:
            l.alertes.append("Historique Jira tronqué, durée non garantie")
        if t.cle in dormants:
            l.alertes.append(DORMANT)
        if l.mini != l.maxi:
            l.alertes.append("Demi-journée d'absence dont la moitié n'est pas précisée")
        res.append(l)
    absences = {affiches[i]: e for i, e in etats.items() if e}
    notes = {
        "candidats": len(retenus),
        "conges": notes_conges,
        "absences": [f"{n} : " + ", ".join(f"{j:%d/%m}" + (" (demi-journée)" if v == "demi" else "")
                                           for j, v in sorted(e.items())) for n, e in absences.items()],
        "sans_temps": sorted(sans_temps),
        "chevauchements": _chevauchements(res),
    }
    return res, notes


def _chevauchements(lignes):
    par_personne = {}
    for l in lignes:
        par_personne.setdefault(l.personne, []).append(l)
    res = []
    for nom, ls in sorted(par_personne.items(), key=lambda x: normaliser(x[0])):
        cles = set()
        for i, a in enumerate(ls):
            for b in ls[i + 1:]:
                if any(temps_par_demi_journee(_croiser(a.intervalles, *iv)) for iv in b.intervalles):
                    cles |= {a.ticket.cle, b.ticket.cle}
        if cles:
            res.append(f"{nom} ({', '.join(sorted(cles, key=ordre_cle))})")
    return res


def ordre_cle(cle):
    p, _, n = cle.rpartition("-")
    return p, int(n) if n.isdigit() else 0


def rattacher_epics(lignes, client, projet, champs):
    """Epic direct ou via le parent, lu dans le seul projet demandé."""
    tickets = {l.ticket.cle: l.ticket for l in lignes}
    parents = {t.parent for t in tickets.values() if t.parent and not t.epic}
    bruts = client.par_cles(projet, parents, ["issuetype", "summary", *filter(None, [champs["epic"]])]) if parents else {}
    epic_de = {}
    for t in tickets.values():
        e = t.epic
        if not e and t.parent in bruts:
            p = bruts[t.parent]
            e = t.parent if est_epic(p) else (p["fields"].get(champs["epic"]) if champs["epic"] else "") or ""
        epic_de[t.cle] = e
    champ_version = champs["version"] or "fixVersions"
    cles = set(filter(None, epic_de.values()))
    epics = client.par_cles(projet, cles, ["summary", champ_version]) if cles else {}
    for l in lignes:
        cle = epic_de[l.ticket.cle]
        if cle in epics:
            f = epics[cle]["fields"]
            l.epic, l.version = " ".join((f.get("summary") or cle).split()), texte_champ(f.get(champ_version))
        elif cle:
            l.epic = f"{cle} (Epic hors projet ou inaccessible)"
    lignes.sort(key=lambda l: (normaliser(l.personne), l.epic != "", normaliser(l.epic), ordre_cle(l.ticket.cle)))
