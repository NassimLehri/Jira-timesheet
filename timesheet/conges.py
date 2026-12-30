"""Lecture seule de la grille de présences (.xlsx / .xlsm), sans dépendance.

La disposition est détectée : une ligne (ou une colonne) de dates, et les noms
des personnes en regard. Plusieurs blocs successifs dans l'onglet sont acceptés.
"""
import io
import re
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET

from .calendrier import MOIS, lire_date_jira, normaliser

LEGENDE = {"present": ["1"], "absent": ["C", "a"], "demi": ["0,5"]}  # valeurs proposées, modifiables
DATES_MINI = 5
PORTEE_MOIS = 10  # lignes possibles entre les mois et les numéros de jour (semaines, sprints, initiales…)
JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_SEMAINE = "(?:" + "|".join(f"{j}|{j[:3]}|{j[:2]}|{j[0]}" for j in JOURS) + r")\.?\s*"
RE_JOUR = re.compile(rf"(?:{_SEMAINE})?(\d\d?)(?:\s*{_SEMAINE})?")
RE_JOUR_MOIS = re.compile(rf"(?:{_SEMAINE})?(\d\d?)[\s/.-]+(\d\d?|[^\W\d]{{3,}})\.?(?:[\s/.-]+(\d{{4}}|\d\d))?")


class ErreurConges(Exception):
    pass


def annee_onglet(nom):
    m = re.search(r"\b(20\d\d)\b", nom)
    return int(m[1]) if m else None


def prefixe_onglet(nom):
    """« Equipe A 2026 » -> « Equipe A » ; chaîne vide si l'onglet ne suit pas cette forme."""
    m = re.match(r"\s*(.*?\S)\s+20\d\d\b", nom)
    return m[1] if m else ""


def onglets_periode(noms, annee, mois, prefixe=""):
    """Onglets « préfixe année » de la période : l'année du rapport, plus la précédente en janvier
    et la suivante en décembre. Sans préfixe connu, il est déduit s'il n'y en a qu'un possible."""
    annees = [annee] + ([annee - 1] if mois == 1 else [annee + 1] if mois == 12 else [])
    if not prefixe:
        possibles = {normaliser(p): p for n in noms if annee_onglet(n) == annee and (p := prefixe_onglet(n))}
        if len(possibles) != 1:
            return {"onglets": [], "manquants": [], "prefixe": ""}
        prefixe = next(iter(possibles.values()))
    choisis, manquants = [], []
    for a in annees:
        cherche = normaliser(f"{prefixe} {a}")
        exacts = [n for n in noms if normaliser(n) == cherche]
        contient = [n for n in noms if f" {cherche} " in f" {normaliser(n)} "]
        # Plusieurs onglets possibles (une copie, par exemple) : ne pas choisir à la place de la personne.
        trouves = exacts or contient
        if len(trouves) == 1:
            choisis.append(trouves[0])
        else:
            manquants.append(f"{prefixe} {a}")
    return {"onglets": choisis, "manquants": manquants, "prefixe": prefixe}


def _local(e):
    return e.tag.rsplit("}", 1)[-1]


def _colonne(ref):
    n = 0
    for c in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(c) - 64
    return n - 1


def _code(valeur):
    """Forme comparable d'une cellule : 1.0 -> « 1 », 0.5 -> « 0,5 », « C » -> « c »."""
    t = str(valeur).strip().replace(",", ".")
    try:
        return f"{float(t):g}".replace(".", ",")
    except ValueError:
        return t.lower()


class Classeur:
    def __init__(self, donnees, nom):
        self.nom, self.lecture = nom, None  # lecture : origine SharePoint, le cas échéant
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(donnees))
            classeur = self._xml("xl/workbook.xml")
            rels = {r.get("Id"): r.get("Target") for r in self._xml("xl/_rels/workbook.xml.rels")}
        except (zipfile.BadZipFile, KeyError, ET.ParseError):
            raise ErreurConges("Classeur illisible : format .xlsx ou .xlsm attendu, sans mot de passe.")
        self._feuilles, date1904 = {}, False
        for e in classeur.iter():
            if _local(e) == "sheet":
                rid = next((v for k, v in e.attrib.items() if k.endswith("}id")), None)
                cible = rels.get(rid, "")
                self._feuilles[e.get("name")] = cible.lstrip("/") if cible.startswith("/") else "xl/" + cible
            elif _local(e) == "workbookPr":
                date1904 = e.get("date1904") in ("1", "true")
        self._origine = date(1904, 1, 1) if date1904 else date(1899, 12, 30)
        self._chaines = []
        if "xl/sharedStrings.xml" in self._zip.namelist():
            for si in self._xml("xl/sharedStrings.xml"):
                self._chaines.append(self._texte(si))
        self.modifie = None
        try:
            for e in self._xml("docProps/core.xml"):
                if _local(e) == "modified" and e.text:
                    self.modifie = lire_date_jira(e.text)
        except (KeyError, ValueError, ET.ParseError):
            pass

    def _xml(self, nom):
        return ET.fromstring(self._zip.read(nom))

    @staticmethod
    def _texte(noeud):
        # Les annotations phonétiques (rPh) ne font pas partie du texte.
        morceaux = []
        for e in noeud:
            if _local(e) == "t":
                morceaux.append(e.text or "")
            elif _local(e) == "r":
                morceaux += [t.text or "" for t in e if _local(t) == "t"]
        return "".join(morceaux)

    @property
    def onglets(self):
        return list(self._feuilles)

    def cellules(self, onglet):
        """{(ligne, colonne): valeur}, cellules fusionnées étendues."""
        if onglet not in self._feuilles:
            raise ErreurConges(f"Onglet « {onglet} » introuvable.")
        res, fusions = {}, []
        try:
            racine = self._xml(self._feuilles[onglet])
        except (KeyError, ET.ParseError):
            raise ErreurConges(f"Onglet « {onglet} » illisible.")
        for e in racine.iter():
            if _local(e) == "c" and e.get("r"):
                v = next((x for x in e if _local(x) in ("v", "is")), None)
                if v is None:
                    continue
                if _local(v) == "is":
                    val = self._texte(v)
                elif e.get("t") == "s":
                    val = self._chaines[int(v.text)]
                elif e.get("t") in ("str", "e", "b", "d"):
                    val = v.text or ""
                else:
                    val = float(v.text) if v.text else ""
                if val != "":
                    res[int(re.search(r"\d+", e.get("r")).group()) - 1, _colonne(e.get("r"))] = val
            elif _local(e) == "mergeCell":
                fusions.append(e.get("ref"))
        for ref in fusions:
            a, _, b = ref.partition(":")
            b = b or a
            l1, l2 = (int(re.search(r"\d+", x).group()) - 1 for x in (a, b))
            c1, c2 = _colonne(a), _colonne(b)
            if (l1, c1) in res and (l2 - l1 + 1) * (c2 - c1 + 1) <= 400:
                for l in range(l1, l2 + 1):
                    for c in range(c1, c2 + 1):
                        res[l, c] = res[l1, c1]
        return res

    def _date(self, v):
        if isinstance(v, float):
            return self._origine + timedelta(int(v)) if v == int(v) and 36000 < v < 73000 else None
        t = str(v).strip()
        for motif, forme in ((r"\d{4}-\d\d-\d\d", "%Y-%m-%d"), (r"\d\d?/\d\d?/\d{4}", "%d/%m/%Y")):
            m = re.search(motif, t)
            if m:
                try:
                    return datetime.strptime(m.group(), forme).date()
                except ValueError:
                    pass
        return None

    @staticmethod
    def _numero_mois(mot):
        """1 à 12 pour « janvier », « janv »… ; None si le mot n'en désigne pas un seul."""
        trouves = [i for i, m in enumerate(MOIS, 1) if len(mot) >= 3 and normaliser(m).startswith(mot)]
        return trouves[0] if len(trouves) == 1 else None

    def _mois(self, v, annee):
        """(année, mois) d'une cellule d'en-tête : date, ou texte « janvier 2026 »."""
        d = self._date(v)
        if d:
            return d.year, d.month
        mots = normaliser(v).split() if isinstance(v, str) else []
        numero = self._numero_mois(mots[0]) if mots else None
        an = next((int(m) for m in mots[1:] if re.fullmatch(r"20\d\d", m)), annee)
        return (an, numero) if numero and an else None

    def _ligne_mois(self, ligne, annee):
        """{colonne: (année, mois)}. Dans « lun mar mer… », « mar » est un mardi, pas le mois de mars."""
        premiers = {c: (normaliser(v).split() or [""])[0] for c, v in ligne.items() if isinstance(v, str)}
        semaine = len({m for m in premiers.values() if m in ("lun", "mer", "jeu", "ven", "sam", "dim")}) >= 2
        return {c: x for c, v in ligne.items()
                if not (semaine and premiers.get(c) == "mar") and (x := self._mois(v, annee))}

    def _jour(self, v, annee):
        """Date complète, numéro de jour, ou None : 3, « 3 », « lun. 3 », « 03/01 », « 3-janv. »…"""
        d = self._date(v)
        if d:
            return d
        if isinstance(v, float):
            return int(v) if v == int(v) and 1 <= v <= 31 else None
        t = str(v).strip().lower()
        if m := RE_JOUR.fullmatch(t):
            return int(m[1]) if 1 <= int(m[1]) <= 31 else None
        if m := RE_JOUR_MOIS.fullmatch(t):
            mois = int(m[2]) if m[2].isdigit() else self._numero_mois(normaliser(m[2]))
            an = int(m[3]) + (2000 if len(m[3]) == 2 else 0) if m[3] else annee
            try:
                return date(an, mois, int(m[1])) if an and mois else None
            except ValueError:
                pass
        return None

    @staticmethod
    def _plage(dates, ecart):
        """Plus longue suite de jours croissants, sans trou de plus de ecart jours, ou {}."""
        suites = [[]]
        for c in sorted(dates):
            if suites[-1] and not 0 <= (dates[c] - dates[suites[-1][-1]]).days <= ecart:
                suites.append([])
            suites[-1].append(c)
        plage = {c: dates[c] for c in max(suites, key=lambda s: len({dates[c] for c in s}))}
        distincts = sorted(set(plage.values()))
        # Une date par mois ou par semaine : c'est un titre ou un récapitulatif, pas une grille de jours.
        if len(distincts) < DATES_MINI or (distincts[-1] - distincts[0]).days > 4 * (len(distincts) - 1):
            return {}
        return plage

    def _entete(self, ligne, mois, annee):
        """{colonne: jour} si la ligne est un en-tête de jours, sinon {}. mois : lignes de mois proches."""
        lus = {c: x for c, v in ligne.items() if (x := self._jour(v, annee))}
        plage = self._plage({c: x for c, x in lus.items() if isinstance(x, date)}, 31)
        if plage:
            return plage
        nums = {c: x for c, x in lus.items() if isinstance(x, int)}
        meilleure = {}
        for m in mois:
            dates = {}
            for c, n in nums.items():
                avant = [k for k in m if k <= c]
                try:
                    if avant:
                        dates[c] = date(*m[max(avant)], n)
                except ValueError:
                    pass
            plage = self._plage(dates, 7)
            # Presque tous les numéros doivent former une seule suite de jours, sinon les mois sont mal placés.
            if len(plage) >= 0.9 * len(nums) and len(plage) >= len(meilleure):
                meilleure = plage
        return meilleure

    def _blocs(self, cellules, annee=None, colonne=None, debut=0):
        """{textes de la ligne: {jour: [codes]}} en supposant les dates en ligne. colonne : celle des noms, si elle est
        connue ; debut : première ligne de personnes, les en-têtes étant lus au-dessus."""
        lignes = {}
        for (l, c), v in cellules.items():
            lignes.setdefault(l, {})[c] = v
        res, entete, mois = {}, {}, {}
        for l in sorted(lignes):
            m = self._ligne_mois(lignes[l], annee)
            if m:
                mois[l] = m
            mois = {k: v for k, v in mois.items() if l - k <= PORTEE_MOIS}
            neuf = self._entete(lignes[l], list(mois.values()), annee)
            if neuf:
                entete, mois = neuf, {}
                continue
            if not entete or l < debut:
                continue
            premiere = min(entete)
            textes = tuple(dict.fromkeys(str(v).strip() for c, v in sorted(lignes[l].items())
                                         if (c < premiere if colonne is None else c == colonne) and isinstance(v, str) and normaliser(v)))
            if textes:
                b = res.setdefault(textes, {})
                for c, d in entete.items():
                    b.setdefault(d, [])
                    if c in lignes[l]:
                        b[d].append(lignes[l][c])
        return res

    def _apercu_entetes(self, cellules, annee):
        """Premières lignes remplies, pour comprendre une grille refusée. Les textes libres (noms) sont masqués."""
        lignes = {}
        for (l, c), v in cellules.items():
            lignes.setdefault(l, []).append((c, v))

        def montrer(v):
            d = self._date(v)
            if d:
                return f"{d:%d/%m/%Y}"
            if isinstance(v, float):
                return f"{v:g}"
            t = " ".join(v.split())
            connu = self._jour(v, annee) or self._mois(v, annee) or normaliser(t) in {j[:n] for j in JOURS for n in (1, 2, 3, 9)}
            return f"« {t} »" if connu and len(t) <= 20 else "texte"
        res = []
        for l in sorted(l for l, cs in lignes.items() if len(cs) >= DATES_MINI)[:8]:
            cs = sorted(lignes[l])
            debut = [montrer(v) for _, v in cs[:9]]
            res.append(f"- ligne {l + 1}, {len(cs)} cellules : {', '.join(debut)}{'…' if len(cs) > 9 else ''}")
        return "\n".join(res) or "- aucune ligne d'au moins cinq cellules remplies"

    def grille(self, onglets, colonne="", ligne=""):
        """Fusionne les onglets : {textes de la ligne: {jour: [codes]}}. colonne : lettre de la colonne des noms ;
        ligne : numéro de la première ligne de noms."""
        if ligne and not re.fullmatch(r"[1-9]\d{0,5}", ligne):
            raise ErreurConges(f"Première ligne des noms : un numéro est attendu, par exemple 8, au lieu de « {ligne} ».")
        debut = int(ligne) - 1 if ligne else 0
        if colonne and not re.fullmatch(r"[A-Z]{1,3}", colonne):
            raise ErreurConges(f"Colonne des noms : une lettre est attendue, par exemple C, au lieu de « {colonne} ».")
        total, lus, self.ignores, self.details = {}, {}, [], []
        for o in onglets:
            cel = self.cellules(o)
            an = annee_onglet(o)
            droit = self._blocs(cel, an, _colonne(colonne) if colonne else None, debut)
            if (colonne or ligne) and not droit and self._blocs(cel, an):
                ou = " ".join([f"dans la colonne {colonne}"] * bool(colonne) + [f"à partir de la ligne {ligne}"] * bool(ligne))
                raise ErreurConges(f"Onglet « {o} » : aucun nom {ou}. Corrigez la colonne ou la première ligne des noms.")
            tourne = {} if droit and (colonne or ligne) else self._blocs({(c, l): v for (l, c), v in cel.items()}, an)

            def poids(b):
                return sum(bool(v) for jours in b.values() for v in jours.values())
            bloc = max(droit, tourne, key=poids)
            if not bloc:
                self.ignores.append(o)
                self.details.append(f"Début de l'onglet « {o} » :\n{self._apercu_entetes(cel, an)}")
                continue
            lus[o] = bloc
        if not lus:
            raise ErreurConges(f"Onglet(s) « {', '.join(onglets)} » : aucune suite de dates reconnue, la grille n'a pas pu être lue.\n"
                               + "\n".join(self.details))
        annees = {annee_onglet(o) for o in lus}
        for o, bloc in lus.items():
            an = annee_onglet(o)
            for textes, jours in bloc.items():
                cible = total.setdefault(textes, {})
                for d, codes in jours.items():
                    # Chaque année est lue dans son propre onglet, même si un autre déborde sur elle.
                    if an is None or d.year == an or d.year not in annees:
                        cible.setdefault(d, []).extend(codes)
        return total


class Presences:
    """Interprète la grille pour les personnes vues dans Jira."""

    def __init__(self, classeur, onglets, legende=None, correspondances=None, colonne="", ligne=""):
        self.classeur, self.onglets = classeur, onglets
        self.grille = classeur.grille(onglets, colonne.strip().upper(), ligne.strip())
        self.ignores, self.details = classeur.ignores, classeur.details
        self.codes = {}
        for etat, codes in (legende or LEGENDE).items():
            for c in codes:
                if self.codes.setdefault(_code(c), etat) != etat:
                    raise ErreurConges(f"Légende ambiguë : le code « {c} » a deux significations.")
        self.correspondances = {normaliser(k): v for k, v in (correspondances or {}).items()}
        # Les totaux, sprints et titres de la feuille ne sont pas des personnes.
        self.personnes = {t: j for t, j in self.grille.items() if self._est_personne(j)}

    def _est_personne(self, jours):
        codes = [_code(v) for d, vs in jours.items() if d.weekday() < 5 for v in vs]
        return bool(codes) and sum(c in self.codes for c in codes) * 2 >= len(codes)

    @staticmethod
    def _variantes(textes):
        # Nom et prénom peuvent occuper deux colonnes voisines ; l'équipe ou le rôle précèdent parfois.
        return [*textes, *(f"{a} {b}" for a, b in zip(textes, textes[1:])), " ".join(textes)]

    def _lignes(self, personne):
        return self._chercher(self.correspondances.get(normaliser(personne)) or personne)

    def _chercher(self, nom):
        mots = sorted(normaliser(nom).split())
        return [t for t in self.personnes if any(sorted(normaliser(n).split()) == mots for n in self._variantes(t))]

    def _bloc(self, personne):
        """Jours de la personne, ou None si elle est absente de la grille ou ambiguë."""
        res = {}
        for t in self._lignes(personne):  # une ligne par onglet ou par bloc : elles se complètent
            for d, codes in self.personnes[t].items():
                if codes and res.get(d) and {*map(_code, codes)} != {*map(_code, res[d])}:
                    return None  # deux lignes se contredisent : homonymes possibles
                res[d] = codes or res.get(d, [])
        return res or None

    def _libelles(self, connus):
        """{ligne: prénom et nom}, sans l'équipe ni le rôle.

        La colonne du nom est celle où l'on retrouve des personnes de Jira ; à défaut, celle qui varie le plus."""
        lignes, places = list(self.personnes), Counter()
        cherches = {" ".join(sorted(normaliser(n).split())) for n in connus}

        def extrait(t, fin, taille):  # positions comptées depuis la fin : le rôle ou l'équipe peut manquer au début
            return " ".join(t[len(t) - fin - taille:len(t) - fin]) if len(t) >= fin + taille else ""
        for t in lignes:
            for taille in (1, 2):
                for fin in range(len(t) - taille + 1):
                    if " ".join(sorted(normaliser(extrait(t, fin, taille)).split())) in cherches:
                        places[fin, taille] += 1
        if places:
            place = places.most_common(1)[0][0]
        else:
            varie = {f: len({normaliser(extrait(t, f, 1)) for t in lignes} - {""}) for f in range(max(map(len, lignes), default=0))}
            meilleur = max(varie, key=lambda f: varie[f], default=None)
            seuls = [f for f in varie if varie[f] == varie[meilleur]]
            # Un nom et un prénom peuvent occuper deux colonnes ; au-delà, rien ne permet de choisir.
            place = (seuls[0], len(seuls)) if len(seuls) <= 2 and seuls[-1] - seuls[0] == len(seuls) - 1 else None
        return {t: (place and extrait(t, *place)) or " ".join(t) for t in lignes}

    def _ecarter_conflits(self, connus):
        """Retire les choix manuels qui visent la ligne d'une autre personne connue : {personne: nom de la ligne}."""
        conflits = {}
        for n in connus:
            choix = self.correspondances.get(normaliser(n))
            if choix:
                visees = set(self._chercher(choix))
                autre = next((a for a in connus if normaliser(a) != normaliser(n) and visees & set(self._chercher(a))), None)
                if autre:
                    conflits[n] = autre
        for n in conflits:
            del self.correspondances[normaliser(n)]
        return conflits

    def rapprocher(self, noms, libelles, connus, conflits):
        """Pour chaque nom Jira : retrouvé ou non, avec une proposition si une seule ligne ressemble."""
        def ressemble(nom, textes):
            mots = normaliser(nom).split()
            for v in self._variantes(textes):
                g = normaliser(v).split()
                # « Alice », « Alice M. » ou « A. MARTIN » : chaque mot en abrège un du nom, dont un entier.
                if g and len(g) <= len(mots) and any(len(x) >= 3 and x in mots for x in g):
                    reste = list(mots)
                    for x in sorted(g, key=len, reverse=True):
                        m = next((y for y in reste if y == x or (len(x) == 1 and y.startswith(x))), None)
                        if m is None:
                            break
                        reste.remove(m)
                    else:
                        return True
            return False
        prises = {t for n in connus for t in self._lignes(n)}
        libres = [t for t in self.personnes if t not in prises]
        res = []
        for n in noms:
            trouve = self._bloc(n) is not None
            propose = "" if trouve or n in conflits else self._proposition(n, connus, libres, ressemble)
            choix = self._lignes(n) if normaliser(n) in self.correspondances else []
            res.append({"nom": n, "trouve": trouve, "propose": libelles.get(propose, ""), "conflit": conflits.get(n, ""),
                        "choix": libelles[choix[0]] if choix else ""})
        return res

    @staticmethod
    def _proposition(nom, noms, libres, ressemble):
        candidats = [t for t in libres if ressemble(nom, t)]
        if len(candidats) != 1 or sum(ressemble(n, candidats[0]) for n in noms) != 1:
            return ""
        return candidats[0]

    def etats(self, personne, jours):
        """({jour: absent|demi}, [remarques]) pour les jours ouvrés donnés."""
        bloc = self._bloc(personne)
        if bloc is None:
            return {}, [f"{personne} : absent(e) de la grille ou nom ambigu, aucune absence déduite"]
        etats, inconnus, vides, contradictoires = {}, [], [], []
        for j in jours:
            codes = {_code(c) for c in bloc.get(j, [])}
            if not codes:
                vides.append(f"{j:%d/%m}")
                continue
            lus = {self.codes.get(c) for c in codes}
            if None in lus:
                inconnus.append(f"{j:%d/%m} (« {', '.join(sorted(c for c in codes if c not in self.codes))} »)")
            elif len(lus) > 1:
                contradictoires.append(f"{j:%d/%m}")
            elif lus != {"present"}:
                etats[j] = lus.pop()
        notes = []
        if vides:
            notes.append(f"{personne} : présence non renseignée le {', '.join(vides)}, rien n'est déduit")
        if inconnus:
            notes.append(f"{personne} : code hors légende le {', '.join(inconnus)}, rien n'est déduit")
        if contradictoires:
            notes.append(f"{personne} : valeurs contradictoires le {', '.join(contradictoires)}, rien n'est déduit")
        return etats, notes

    def apercu(self, noms=None, autres=()):
        """Résumé pour contrôle ; noms : personnes Jira à rapprocher, si elles sont connues ; autres : personnes
        Jira hors du périmètre, dont la ligne ne doit pas être attribuée à quelqu'un d'autre."""
        connus = list(dict.fromkeys([*(noms or []), *autres]))
        conflits, libelles = self._ecarter_conflits(connus), self._libelles(connus)
        siennes = {t for n in connus for t in self._chercher(n)}
        jours = sorted({d for b in self.grille.values() for d in b})
        if not jours:
            raise ErreurConges("Les dates de la grille ne correspondent pas à l'année de l'onglet.")
        codes = {}
        blocs = [b for n in noms or [] if (b := self._bloc(n))] or list(self.personnes.values())
        for b in blocs:
            for d, vs in b.items():
                for v in vs:
                    if d.weekday() < 5:
                        codes[_code(v)] = codes.get(_code(v), 0) + 1
        return {
            "du": f"{jours[0]:%d/%m/%Y}", "au": f"{jours[-1]:%d/%m/%Y}",
            "lignes": sorted(set(libelles.values()), key=normaliser),
            "libres": sorted({l for t, l in libelles.items() if t not in siennes}, key=normaliser),
            "personnes": self.rapprocher(noms, libelles, connus, conflits) if noms else None,
            "codes": [{"code": c, "nombre": n, "sens": self.codes.get(c)}
                      for c, n in sorted(codes.items(), key=lambda x: (x[0] in self.codes, -x[1]))[:20]],
            "modifie": f"{self.classeur.modifie:%d/%m/%Y à %H:%M}" if self.classeur.modifie else None,
            "lecture": self.classeur.lecture, "ignores": self.ignores, "details": self.details,
        }
