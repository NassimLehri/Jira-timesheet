"""Heure de Paris, jours fériés, semaines et temps ouvré.

Tous les instants sont manipulés en heure locale de Paris « naïve ». Les changements
d'heure ont lieu le dimanche avant 03:00 : ils n'affectent jamais une plage ouvrée.
(Pas de zoneinfo : la base de fuseaux est absente de Python sous Windows.)
"""
import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone

MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]
OUVERTURE, MILIEU, FERMETURE = time(9), time(13), time(17)


def normaliser(texte):
    """Minuscules, sans accents ni ponctuation, pour comparer des noms."""
    t = unicodedata.normalize("NFKD", str(texte or "")).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9_]+", t.lower()))


def _dernier_dimanche(annee, mois):
    d = date(annee, mois, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def vers_paris(instant):
    """Convertit un datetime avec fuseau en heure locale de Paris, sans fuseau."""
    utc = instant.astimezone(timezone.utc).replace(tzinfo=None)
    ete = datetime.combine(_dernier_dimanche(utc.year, 3), time(1))
    hiver = datetime.combine(_dernier_dimanche(utc.year, 10), time(1))
    return utc + timedelta(hours=2 if ete <= utc < hiver else 1)


def maintenant():
    return vers_paris(datetime.now(timezone.utc)).replace(microsecond=0)


def lire_date_jira(texte):
    """« 2026-12-14T15:30:34.000+0100 » vers l'heure de Paris."""
    texte = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", texte.replace("Z", "+00:00"))
    return vers_paris(datetime.fromisoformat(texte))


def paques(annee):
    """Algorithme de Meeus."""
    a, b, c = annee % 19, annee // 100, annee % 100
    d, e = divmod(b, 4)
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    mois, jour = divmod(h + m - 7 * n + 114, 31)
    return date(annee, mois, jour + 1)


def feries(annee):
    p = paques(annee)
    return {
        date(annee, 1, 1): "Jour de l'an", p + timedelta(1): "Lundi de Pâques",
        date(annee, 5, 1): "Fête du Travail", date(annee, 5, 8): "Victoire 1945",
        p + timedelta(39): "Ascension", p + timedelta(50): "Lundi de Pentecôte",
        date(annee, 7, 14): "Fête nationale", date(annee, 8, 15): "Assomption",
        date(annee, 11, 1): "Toussaint", date(annee, 11, 11): "Armistice 1918",
        date(annee, 12, 25): "Noël",
    }


def ouvre(jour):
    return jour.weekday() < 5 and jour not in feries(jour.year)


def lundis_du_mois(annee, mois):
    d = date(annee, mois, 1)
    d += timedelta(days=-d.weekday() % 7)
    res = []
    while d.month == mois:
        res.append(d)
        d += timedelta(7)
    return res


def debut(jour):
    return datetime.combine(jour, time())


def jours(d1, d2):
    """Jours civils touchés par l'intervalle [d1, d2[."""
    j = d1.date()
    while debut(j) < d2:
        yield j
        j += timedelta(1)


def temps_par_demi_journee(intervalles):
    """{jour: [secondes le matin, secondes l'après-midi]} pour les jours ouvrés."""
    res = {}
    for d1, d2 in intervalles:
        for j in jours(d1, d2):
            if not ouvre(j):
                continue
            for i, (h1, h2) in enumerate(((OUVERTURE, MILIEU), (MILIEU, FERMETURE))):
                s = (min(d2, datetime.combine(j, h2)) - max(d1, datetime.combine(j, h1))).total_seconds()
                if s > 0:
                    res.setdefault(j, [0, 0])[i] += s
    return res


def temps_ouvre(intervalles, presence=None):
    """(minimum, maximum) en secondes, après déduction des absences confirmées.

    presence : {jour: 'absent' | 'demi' | ...}. Pour une demi-journée dont la moitié
    n'est pas connue, les deux hypothèses sont calculées ; elles donnent le même
    résultat quand le ticket couvre toute la journée.
    """
    mini = maxi = 0
    for j, (matin, aprem) in temps_par_demi_journee(intervalles).items():
        etat = (presence or {}).get(j)
        if etat == "absent":
            continue
        if etat == "demi":
            mini += min(matin, aprem)
            maxi += max(matin, aprem)
        else:
            mini += matin + aprem
            maxi += matin + aprem
    return mini, maxi


# --- Mise en forme -----------------------------------------------------------

def heures(s):
    if s <= 0:
        return "0 h"
    if s < 60:
        return "< 1 min"
    return f"{s / 3600:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " h"


def duree(mini, maxi):
    a, b = heures(mini), heures(maxi)
    return a if a == b else f"entre {a} et {b}"


def heures_minutes(s):
    if s <= 0:
        return "0 h 00"
    if s < 60:
        return "< 1 min"
    m = int(s / 60 + 0.5)
    return f"{m // 60} h {m % 60:02d}"


def jour_long(d, annee=True):
    return f"{d.day} {MOIS[d.month - 1]}" + (f" {d.year}" if annee else "")


def instant_long(t, annee=False):
    return f"{jour_long(t, annee)} à {t:%H:%M}"


def titre_semaine(lundi, arret):
    dim = lundi + timedelta(6)
    if lundi.year != dim.year:
        plage = f"{jour_long(lundi)} au {jour_long(dim)}"
    elif lundi.month != dim.month:
        plage = f"{jour_long(lundi, False)} au {jour_long(dim)}"
    else:
        plage = f"{lundi.day} au {jour_long(dim)}"
    if arret >= debut(lundi + timedelta(7)):
        arret = debut(lundi + timedelta(7)) - timedelta(minutes=1)
    return f"Semaine du {plage} — arrêtée au {instant_long(arret)}"
