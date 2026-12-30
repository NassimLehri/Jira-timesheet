"""Rendu HTML et Markdown, relecture des rapports existants et contrôle croisé.

Les deux fichiers sont la seule source des archives : les sections déjà arrêtées
sont recopiées telles quelles, y compris celles des rapports produits par l'agent.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from html import escape, unescape
from pathlib import Path

from .calendrier import MOIS, duree, heures_minutes, normaliser, titre_semaine

ICI = Path(__file__).parent
MARQUE = "<!-- timesheet-jira -->"
ORIGINE = ("<!-- origine -->", "<!-- /origine -->")
AUCUNE = "Aucune transition de statut cette semaine"

GENERAL = [
    ("Classement mensuel", "Une semaine va du lundi au dimanche et appartient au mois de son lundi. "
     "Les semaines archivées sont conservées sans modification."),
    ("Mesure", "Temps ouvré écoulé par attribution de ticket, limité à sa durée de vie et à la semaine : du lundi au "
     "vendredi de 09:00 à 17:00, heure de Paris, hors jours fériés. Ce ne sont ni des heures de travail réalisées, "
     "ni des worklogs, ni une mesure de performance."),
    ("Chevauchements", "Les tickets attribués simultanément peuvent se chevaucher ; leurs durées ne doivent pas être "
     "additionnées comme du temps de travail individuel."),
    ("Statuts", "Durées et transitions de statut calculées pour le ticket sur la semaine, indépendamment de la personne "
     "assignée et des congés. L’absence de transition ne prouve pas une absence d’activité."),
    ("Epic et sprints", "Les tickets sont regroupés par Epic, directement ou via leur parent. Titre, type, sprints, Epic, "
     "version souhaitée et date de mise à jour sont les valeurs Jira au moment de l’extraction, pas des valeurs historiques."),
]


@dataclass
class Semaine:
    lundi: object
    arret: datetime
    html: str
    md: str


# --- Rendu d'une semaine -----------------------------------------------------

def _md(texte):
    texte = escape(str(texte), quote=False)
    return re.sub(r"([\\\[\]|_*`])", r"\\\1", texte)


def _statuts(ligne):
    return " ; ".join(f"{n} : {heures_minutes(s)}" for n, s in ligne.statuts)


def _transitions(ligne):
    return " ; ".join(f"{t:%d/%m %H:%M:%S} {a} → {b}" for t, a, b in ligne.transitions) or AUCUNE


def rendre_semaine(lundi, arret, lignes, notes, url):
    titre = titre_semaine(lundi, arret)
    return Semaine(lundi, arret, _semaine_html(titre, lignes, notes, url), _semaine_md(titre, lignes, notes, url))


def _grouper(lignes, cle):
    res = {}
    for l in lignes:
        res.setdefault(cle(l), []).append(l)
    return res


def _icone(ligne, url):
    return ligne.ticket.icone if ligne.ticket.icone.startswith(url + "/") else ""


def _semaine_html(titre, lignes, notes, url):
    e = escape
    out = [f'<section class="week"><h2>{e(titre)}</h2>',
           '<details class="week-notes" open><summary>Instantané et limites de la semaine</summary><ul>'
           + "".join(f"<li><strong>{e(a)} :</strong> {e(b)}</li>" for a, b in notes) + "</ul></details>"]
    if not lignes:
        out.append("<p>Aucune attribution à afficher pour cette semaine.</p>")
    entete = "".join(f'<th scope="col">{c}</th>' for c in
                     ("Personne", "Epic", "Ticket", "Temps ouvré", "Dates Jira", "Sprint(s)"))
    for personne, ls in _grouper(lignes, lambda l: l.personne).items():
        def epic(l, sans):
            v = f'<span class="epic-version">Version souhaitée : {e(l.version)}</span>' if l.version else ""
            return (e(l.epic) or sans) + v
        epics = dict.fromkeys(f'<span class="person-epic">{epic(l, "Sans Epic")}</span>' for l in ls)
        out.append(f'<details class="person-group"><summary><span class="person-name">{e(personne)}</span> '
                   f'<span class="person-count">{len(ls)} ticket(s)</span><span class="person-epics">{"".join(epics)}'
                   f'</span></summary><div class="table-shell"><table><thead><tr>{entete}</tr></thead><tbody>')
        for l in ls:
            t, img = l.ticket, _icone(l, url)
            img = f'<img src="{e(img)}" alt="" width="16" height="16"> ' if img else ""
            resume = "Statuts et transitions de la semaine" if l.transitions else "⚠ " + AUCUNE
            flags = "".join(f'<span class="flag">⚠ {e(a)}</span>' for a in l.alertes)
            sprints = "".join(f'<span class="sprint-tag">{e(s)}</span>' for s in t.sprints) \
                or '<span class="no-sprint">Aucun sprint renseigné dans Jira</span>'
            out.append(
                f'<tr><td class="person" data-label="Personne">{e(personne)}</td>'
                f'<td class="epic" data-label="Epic">{epic(l, "—")}</td>'
                f'<td data-label="Ticket"><span class="ticket-type">{img}{e(t.type)}</span> '
                f'<a class="ticket-key" href="{e(url)}/browse/{e(t.cle)}" target="_blank" rel="noopener noreferrer">{e(t.cle)}</a>'
                f'<span class="summary">{e(t.titre)}</span>{flags}<details class="status-details" open><summary>{resume}</summary>'
                f'<div>Temps par statut : {e(_statuts(l))}</div><div>Transitions : {e(_transitions(l))}</div></details></td>'
                f'<td class="hours" data-label="Temps ouvré">{e(duree(l.mini, l.maxi))}</td>'
                f'<td class="dates" data-label="Dates Jira">Créé le {t.cree:%d/%m/%Y}<br>Mis à jour le {t.maj:%d/%m/%Y}</td>'
                f'<td class="sprints" data-label="Sprint(s)">{sprints}</td></tr>')
        out.append("</tbody></table></div></details>")
    return "\n".join(out + ["</section>"])


def _semaine_md(titre, lignes, notes, url):
    out = [f"## {titre}", ""]
    out += [f"- **{_md(a)} :** {_md(b)}" for a, b in notes] + [""]
    if not lignes:
        return "\n".join(out + ["Aucune attribution à afficher pour cette semaine."])
    out += ["| Personne | Nom de l’Epic | Tickets associés (clé — temps ouvré écoulé, sprints et statuts) |", "|---|---|---|"]
    for (personne, epic, version), ls in _grouper(lignes, lambda l: (l.personne, l.epic, l.version)).items():
        cases = []
        for l in ls:
            t, img = l.ticket, _icone(l, url)
            alertes = "".join(f" — ⚠ {_md(a)}" for a in l.alertes)
            cases.append(
                (f"![Icône Jira]({img}) " if img else "")
                + f"{_md(t.type)} — {t.cle} ({_md(t.titre)}) — {_md(duree(l.mini, l.maxi))} "
                f"(créé le {t.cree:%d/%m/%Y}, dernière mise à jour le {t.maj:%d/%m/%Y}) — "
                f"Sprints : {_md(', '.join(t.sprints)) or 'aucun sprint renseigné dans Jira'} — "
                f"Statuts sur la semaine : {_md(_statuts(l))} ; {_md(_transitions(l))}{alertes}")
        nom_epic = (_md(epic) or "—") + (f"<br>Version souhaitée : {_md(version)}" if version else "")
        out.append(f"| {_md(personne)} | {nom_epic} | {'<br>'.join(cases)} |")
    return "\n".join(out)


# --- Rapport complet ---------------------------------------------------------

def rendre(projet, annee, mois, semaines, origine_html="", origine_md="", personne=""):
    nom = f"{MOIS[mois - 1]} {annee}"
    sujet = f"{projet} — {personne}" if personne else projet
    e, semaines = escape, sorted(semaines, key=lambda s: s.lundi)
    corps = "\n".join(s.html for s in semaines)
    cles = re.findall(r'<a class="ticket-key"[^>]*>([^<]+)</a>', corps)
    metas = "\n".join(f'<div class="meta-item"><dt>{e(a)}</dt><dd>{e(b)}</dd></div>' for a, b in GENERAL)
    if origine_html:
        origine_html = ('<details class="origine"><summary>Notes d’origine des semaines reprises d’un rapport antérieur</summary>'
                        f"{ORIGINE[0]}{origine_html}{ORIGINE[1]}</details>\n")
    html = f"""<!doctype html>
{MARQUE}
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <title>Rapport Timesheet {e(sujet)} — {nom}</title>
  <style>
{(ICI / "rapport.css").read_text("utf-8")}  </style>
</head>
<body><main class="page">
<header class="hero"><p class="eyebrow">Timesheet · {e(sujet)}</p><h1>Temps ouvré écoulé — {nom}</h1><p class="subtitle">Suivi hebdomadaire par personne, Epic et ticket. Temps d’attribution, pas temps travaillé.</p><div class="stats"><span class="stat">{len(cles)} lignes de tickets</span><span class="stat">{len(set(cles))} tickets distincts</span><span class="stat">Temps ouvré · Europe/Paris</span></div></header>
<div class="filter-bar"><label class="filter-label" for="person-filter">Filtrer par personne<select class="filter-select" id="person-filter"><option value="">Toutes les personnes</option></select></label><label class="filter-label" for="week-filter">Filtrer par semaine<select class="filter-select" id="week-filter"><option value="">Toutes les semaines</option></select></label><button type="button" class="filter-reset" id="filter-reset">Réinitialiser</button><p class="filter-summary" id="filter-summary" aria-live="polite"></p></div>
<dl class="metadata">{metas}</dl>
{corps}
{origine_html}<p class="footnote">Les durées affichées ne représentent pas des heures effectivement travaillées.</p><p class="footnote">Source : <a class="source-link" href="{nom_fichier(projet, annee, mois, personne)}.md">rapport Markdown</a>.</p></main>
<script>
{(ICI / "rapport.js").read_text("utf-8")}</script>
</body></html>
"""
    md = [f"# Rapport mensuel des temps écoulés — {_md(sujet) if personne else projet} — {nom}", MARQUE, ""]
    md += [f"- **{a} :** {b}" for a, b in GENERAL] + [""]
    for s in semaines:
        md += [s.md, ""]
    if origine_md:
        md += ["## Notes d’origine des semaines reprises d’un rapport antérieur", "", ORIGINE[0], origine_md, ORIGINE[1], ""]
    return html, "\n".join(md)


def nom_fichier(projet, annee, mois, personne=""):
    base = f"rapport-{projet.lower()}-{normaliser(MOIS[mois - 1])}-{annee}"
    return f"{base}-{normaliser(personne).replace(' ', '-') or 'moi'}" if personne else base


# --- Relecture ---------------------------------------------------------------

def _titres(sections, lundis, annee):
    """Associe chaque section à son lundi et à son instant d'arrêt (None si illisible)."""
    res = {}
    for titre, texte in sections:
        m = re.match(r"Semaine du (\d+)", titre)
        lundi = next((l for l in lundis if m and l.day == int(m[1])), None)
        if lundi is None:
            raise ValueError(f"Section de semaine non reconnue dans le rapport existant : « {titre} ».")
        if lundi in res:
            raise ValueError(f"Semaine en double dans le rapport existant : « {titre} ».")
        arret, m = None, re.search(r"arrêtée au (\d+)(?:er)? (\S+)(?: \d{4})? à (\d\d):(\d\d)", titre)
        if m and m[2] in MOIS:
            mois = MOIS.index(m[2]) + 1
            arret = datetime(lundi.year + (mois < lundi.month), mois, int(m[1]), int(m[3]), int(m[4]))
        res[lundi] = (texte, arret)
    return res


def relire(html, md, lundis):
    """Sections existantes et notes d'origine : (semaines html, semaines md, origine html, origine md)."""
    sh = [(unescape(re.search(r"<h2>(.*?)</h2>", s, re.S)[1]).strip(), s)
          for s in re.findall(r'<section class="week".*?</section>', html, re.S)]
    avant, *reste = re.split(r"(?m)^## ", md)
    sm = [(s.split("\n", 1)[0].strip(), "## " + s.rstrip()) for s in reste if s.startswith("Semaine du")]
    origines = []
    for texte, legende in ((html, r'<dl class="metadata">.*?</dl>'), (md, None)):
        if MARQUE in texte:
            m = re.search(re.escape(ORIGINE[0]) + r"\n?(.*?)\n?" + re.escape(ORIGINE[1]), texte, re.S)
            origines.append(m[1] if m else "")
        elif legende:
            m = re.search(legende, texte, re.S)
            origines.append(m[0] if m else "")
        else:
            origines.append(avant.split("\n", 1)[-1].strip() if avant.startswith("# ") else avant.strip())
    annee = lundis[0].year
    return _titres(sh, lundis, annee), _titres(sm, lundis, annee), *origines


# --- Contrôle croisé ---------------------------------------------------------

def _nettoyer_md(t):
    return unescape(re.sub(r"\\(.)", r"\1", t)).strip()


def lignes_html(section):
    res = []
    for tr in re.findall(r"<tr><td.*?</tr>", section, re.S):
        res.append(tuple(unescape(re.search(m, tr, re.S)[1]).strip() for m in
                         (r'class="person"[^>]*>(.*?)</td>', r'class="ticket-key"[^>]*>(.*?)</a>', r'class="hours"[^>]*>(.*?)</td>')))
    return res


def lignes_md(section):
    res = []
    for l in section.splitlines():
        if not l.startswith("| ") or l.startswith("| Personne |"):
            continue
        cellules = re.split(r"(?<!\\)\|", l)[1:-1]
        for t in cellules[2].split("<br>"):
            m = re.search(r" — ([A-Z][A-Z0-9_]*-\d+) \(.*\) — (.+?) \(créé le \d", t)
            if not m:
                raise ValueError(f"Ligne Markdown illisible : {t[:120]}")
            res.append((_nettoyer_md(cellules[0]), m[1], _nettoyer_md(m[2])))
    return res


def controler(html, md, lundis, intactes):
    """Liste des écarts entre les deux formats et avec les archives (vide si tout va bien)."""
    erreurs = []
    sh, sm, *_ = relire(html, md, lundis)
    if set(sh) != set(sm):
        erreurs.append("Les deux formats n'ont pas les mêmes semaines.")
    for l in set(sh) & set(sm):
        a, b = lignes_html(sh[l][0]), lignes_md(sm[l][0])
        if sorted(a) != sorted(b):
            erreurs.append(f"Semaine du {l:%d/%m} : lignes différentes entre HTML et Markdown : "
                           f"{sorted(set(a) ^ set(b))[:4]}")
        if len({x[:2] for x in a}) != len(a):
            erreurs.append(f"Semaine du {l:%d/%m} : ligne en double.")
    for s in intactes:
        if sh[s.lundi][0] != s.html or sm[s.lundi][0] != s.md:
            erreurs.append(f"Semaine archivée du {s.lundi:%d/%m} modifiée.")
    return erreurs
