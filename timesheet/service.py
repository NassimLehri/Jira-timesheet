"""Enchaînement : état des semaines, extraction, calcul, contrôle, écriture."""
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from . import calcul, rapport, semaine as semaines
from .calendrier import (MOIS, debut, feries, instant_long, jour_long, lundis_du_mois, temps_ouvre, titre_semaine)


class ErreurRapport(Exception):
    pass


@dataclass
class Demande:
    projet: str
    annee: int
    mois: int
    racine: Path
    exclusions: str = ""
    presences: object = None
    motif_sans_conges: str = ""
    corrections: dict = field(default_factory=dict)  # {lundi ISO: motif facultatif}
    compte: dict = None  # compte connecté si le rapport ne porte que sur lui (voir Jira.moi)

    def __post_init__(self):
        self.projet = self.projet.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]+", self.projet):
            raise ErreurRapport("Clé de projet Jira invalide.")
        if not (1 <= self.mois <= 12 and 2000 <= self.annee <= 2100):
            raise ErreurRapport("Mois ou année invalide.")
        self.dossier = Path(self.racine) / "Timesheet" / self.projet / f"{self.annee}-{self.mois:02d}"
        base = rapport.nom_fichier(self.projet, self.annee, self.mois, self.personne)
        # Un fichier distinct par portée : un rapport personnel ne remplace jamais celui de l'équipe.
        self.html = self.dossier / f"{base}.html"
        self.ancien_md = self.dossier / f"{base}.md"  # produit par les versions antérieures

    @property
    def personne(self):
        return self.compte["nom"] if self.compte else ""


def etat_semaines(d, maintenant):
    """Semaines du mois avec leur action, et contenu relu des rapports existants."""
    lundis = lundis_du_mois(d.annee, d.mois)
    if debut(lundis[0]) > maintenant:
        raise ErreurRapport("Aucune semaine de ce mois n'a encore commencé.")
    if d.ancien_md.exists() and not d.html.exists():
        raise ErreurRapport(f"Le rapport HTML manque dans {d.dossier}, alors que son ancienne version Markdown y est. "
                            "Restaurez le HTML, ou déplacez le fichier .md pour repartir de zéro.")
    sh, origine = {}, ""
    if d.html.exists():
        try:
            sh, origine = rapport.relire(d.html.read_text("utf-8"), lundis)
        except (ValueError, UnicodeDecodeError) as e:
            raise ErreurRapport(f"Rapport existant illisible, rien n'a été modifié. {e}")
        if not sh:
            raise ErreurRapport("Aucune semaine n'a été reconnue dans le rapport existant. Corrigez-le ou déplacez-le "
                                "avant de continuer ; rien n'a été modifié.")
    semaines = []
    for l in lundis:
        if debut(l) > maintenant:
            continue
        fin = debut(l + timedelta(7))
        arret = min(maintenant, fin)
        s = {"lundi": l.isoformat(), "libelle": titre_semaine(l, arret).split(" — ")[0], "encours": maintenant < fin}
        if l not in sh:
            s.update(action="ajouter", detail="absente du rapport")
        else:
            ancien = sh[l][1]
            reste = temps_ouvre([(ancien, fin)])[1] if ancien and ancien < fin else 0
            if reste > 0:
                s.update(action="actualiser", detail=f"provisoire, arrêtée au {instant_long(ancien)}")
            else:
                s.update(action="conserver", detail="archivée" + (f", arrêtée au {instant_long(ancien)}" if ancien else
                                                                  " (instant d'arrêt illisible, conservée par prudence)"))
        semaines.append(s)
    return {"semaines": semaines, "html": sh, "origine": origine}


def _notes(d, lundi, arret, maintenant, n, exclusions, complet, champs, ancien, motif, soucis):
    fin, res = debut(lundi + timedelta(7)), []
    txt = f"Jira lu le {instant_long(maintenant, True)}, heure de Paris."
    if maintenant < fin:
        txt += " Semaine en cours : données provisoires."
    elif maintenant - fin > timedelta(hours=1):
        txt += (" Semaine reconstituée après coup à partir des historiques ; les tickets supprimés ou déplacés "
                "depuis ne peuvent pas être retrouvés.")
    if ancien:
        txt += f" Remplace la version provisoire arrêtée au {instant_long(ancien)}."
    res.append(("Instantané", txt))
    if motif:
        res.append(("Correction", motif))
    if d.personne:
        res.append(("Périmètre", f"Uniquement les tickets attribués à {d.personne}, compte Jira connecté."))
    seuil = arret - calcul.FENETRE
    res.append(("Sélection Jira", f"Projet {d.projet}, tickets et sous-tâches hors Epic, sans filtre de labels, dont l’historique montre un "
                f"changement depuis le {instant_long(seuil, True)}, ou en cours pendant la semaine ; exclus s’ils sont terminés depuis "
                f"avant ce seuil. {n['candidats']} tickets candidats."
                + ("" if complet else " ⚠ Jira a renvoyé moins de tickets qu’annoncé : extraction incomplète.")))
    res.append(("Règles de calcul", "Depuis la version 32 : un ticket en cours est compté même sans changement depuis 14 jours, et le statut "
                "Approuvé, comme tout statut de la catégorie « Terminé » de Jira, met fin au ticket. Les semaines sans cette mention suivent les règles précédentes : "
                "à comparer avec prudence." + "".join(f" ⚠ {s}." for s in soucis)))
    p = d.presences
    if p:
        maj = p.classeur.modifie
        txt = f"{p.classeur.nom}, onglet(s) {', '.join(p.onglets)}"
        if p.classeur.lecture:
            txt += f", {p.classeur.lecture}" + ("" if maj else ".")
        if maj:
            txt += f", enregistré le {instant_long(maj, True)}."
        elif not p.classeur.lecture:
            txt += " ; date d’enregistrement inconnue, fraîcheur non vérifiée."
        if maj and maj < arret:
            txt += " Les absences saisies après cette date ne sont pas connues."
        if p.ignores:
            txt += f" ⚠ Onglet(s) sans grille de dates, ignoré(s) : {', '.join(p.ignores)}."
        txt += " Absences déduites : " + (" ; ".join(n["absences"]) or "aucune") + "."
        if n["conges"]:
            txt += " ⚠ Non vérifié : " + " ; ".join(n["conges"]) + "."
    else:
        txt = (f"⚠ Non vérifiés ({d.motif_sans_conges}) : durées affichées sans déduction de congés, "
               "à interpréter avec prudence.")
    res.append(("Congés", txt))
    f = [f"{nom} le {jour_long(j)}" for j, nom in sorted({**feries(lundi.year), **feries(lundi.year + 1)}.items())
         if lundi <= j < lundi + timedelta(5)]
    if f:
        res.append(("Jours fériés exclus", ", ".join(f) + "."))
    res.append(("Exclusions", f"Intervalles non attribués{' ; ' + str(exclusions) if exclusions.regles else ''}."))
    res.append(("Chevauchements", ("Tickets attribués en parallèle, durées non additionnables : "
                                   + " ; ".join(n["chevauchements"]) if n["chevauchements"] else "Aucun") + "."))
    if n["sans_temps"]:
        res.append(("Sans temps ouvré", "Attributions non affichées car entièrement hors heures ouvrées ou pendant une absence : "
                    + ", ".join(n["sans_temps"]) + "."))
    if not champs["version"]:
        res.append(("Version souhaitée", "Champ introuvable dans Jira ; la version corrigée (fixVersions) de l’Epic est affichée."))
    absents = [nom for k, nom in (("epic", "Epic"), ("sprint", "Sprint")) if not champs[k]]
    if absents:
        res.append(("Champs Jira", f"⚠ Introuvables sur cette instance : {', '.join(absents)}."))
    return res


def generer(d, client, maintenant, progres=lambda texte: None):
    existant = etat_semaines(d, maintenant)
    exclusions = calcul.Exclusions(d.exclusions)
    if not d.presences and not d.motif_sans_conges.strip():
        raise ErreurRapport("Fournissez le fichier de congés ou indiquez pourquoi il n'est pas disponible.")
    a_calculer, intactes, actions = [], [], {}
    lundis = {l.isoformat(): l for l in lundis_du_mois(d.annee, d.mois)}
    for s in existant["semaines"]:
        l, motif = lundis[s["lundi"]], ""
        if s["action"] == "conserver":
            if s["lundi"] not in d.corrections:
                section, arret = existant["html"][l]
                intactes.append(rapport.Semaine(l, arret, section))
                actions[l] = "conservée à l'identique"
                continue
            precedent = existant["html"][l][1]
            motif = "Semaine archivée recalculée à la demande" + (
                f" ; remplace la version arrêtée au {instant_long(precedent)}." if precedent else ".")
            precision = " ".join(d.corrections[s["lundi"]].split())
            if precision:
                motif += f" Motif : {precision}"
        ancien = existant["html"][l][1] if s["action"] == "actualiser" else None
        a_calculer.append((l, min(maintenant, debut(l + timedelta(7))), ancien, motif))
        actions[l] = "corrigée" if motif else {"ajouter": "ajoutée", "actualiser": "actualisée"}[s["action"]]
    if not a_calculer:
        raise ErreurRapport("Toutes les semaines écoulées sont déjà archivées : rien à calculer.")

    progres("Découverte des champs Jira…")
    champs = client.champs()
    # Marge d'un jour : Jira interprète la date dans le fuseau du profil ; le tri exact est fait ensuite.
    seuil = min(a for _, a, _, _ in a_calculer) - calcul.FENETRE - timedelta(1)
    cats, soucis = semaines.categories(client), []
    if not cats:
        soucis.append("Catégories de statut non fournies par Jira : tickets en cours sans changement récent non comptés, fin de vie "
                      "reconnue aux seuls noms Approuvé, Done, Fermé, Terminé, Closed et Canceled")
    bruts, complet = semaines.lire(
        client, d.projet, champs, seuil, None, progres=lambda n, t: progres(f"Lecture des tickets et historiques : {n} / {t}"),
        manque=lambda: soucis.append("Recherche par catégorie de statut refusée par Jira : des tickets en cours sans changement récent "
                                     "peuvent manquer"))
    alias = calcul.alias_personnes(bruts)
    tickets = [calcul.lire_ticket(b, champs, alias) for b in bruts if not calcul.est_epic(b)]

    progres("Calcul des semaines…")
    resultats = [(l, a, anc, mot, *calcul.calculer_semaine(tickets, l, a, exclusions, d.presences,
                                            {alias.get(i, i) for i in d.compte["ids"]} if d.compte else None, cats))
                 for l, a, anc, mot in a_calculer]
    progres("Lecture des Epics…")
    nouvelles, limites = [], []
    for l, arret, ancien, motif, lignes, n in resultats:
        calcul.rattacher_epics(lignes, client, d.projet, champs)
        notes = _notes(d, l, arret, maintenant, n, exclusions, complet, champs, ancien, motif, soucis)
        nouvelles.append(rapport.rendre_semaine(l, arret, lignes, notes, client.url))
        semaine = f"Semaine du {l:%d/%m}"
        limites += [f"{semaine} — {t} : {x}" for t, x in notes if "⚠" in x or t == "Sans temps ouvré"]
        limites += [f"{semaine} — {x.ticket.cle} ({x.personne}) : {a}" for x in lignes for a in x.alertes]

    progres("Contrôle du rapport…")
    # Les notes d'un rapport antérieur ne restent utiles que si l'une de ses semaines est conservée.
    garder = bool(intactes)
    html = rapport.rendre(d.projet, d.annee, d.mois, intactes + nouvelles, existant["origine"] if garder else "", d.personne)
    erreurs = rapport.controler(html, list(lundis.values()), intactes + nouvelles)
    if erreurs:
        raise ErreurRapport("Contrôle en échec, aucun fichier écrit. " + " ".join(erreurs))
    sauvegarde = _ecrire(d, html, maintenant)
    controles = ["Rapport relu : personnes, semaines, clés et durées conformes aux calculs", "Aucune ligne en double"]
    if intactes:
        controles.append(f"{len(intactes)} semaine(s) archivée(s) inchangée(s) au caractère près")
    if complet and not any(t.tronque for t in tickets):
        controles.append(f"{len(bruts)} tickets lus, pagination et historiques complets")
    return {"html": str(d.html.resolve()),
            "sauvegarde": str(sauvegarde.resolve()) if sauvegarde else None,
            "semaines": [f"Semaine du {l.day} {MOIS[l.month - 1]} : {actions[l]}" for l in sorted(actions)],
            "limites": limites, "controles": controles, "personnes": semaines.personnes(bruts, debut(min(l for l, *_ in a_calculer)))}


def _ecrire(d, html, maintenant):
    d.dossier.mkdir(parents=True, exist_ok=True)
    sauvegarde = None
    if d.html.exists():
        sauvegarde = d.dossier / "sauvegardes" / f"{maintenant:%Y%m%d-%H%M%S}"
        sauvegarde.mkdir(parents=True, exist_ok=True)
        shutil.copy2(d.html, sauvegarde / d.html.name)
    tmp = d.html.with_name(d.html.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as sortie:
        sortie.write(html)
    os.replace(tmp, d.html)
    if sauvegarde and d.ancien_md.exists():
        # Il ne serait plus à jour : rangé avec la version précédente, pas supprimé.
        shutil.move(str(d.ancien_md), str(sauvegarde / d.ancien_md.name))
    return sauvegarde
