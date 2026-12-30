"""Fichier de réglages lisible et modifiable à la main (reglages.ini).

Il contient ce que l'application demanderait sinon à chaque lancement. Un champ vide est demandé
dans la page. Le jeton n'y reste jamais : il est chiffré par Windows puis retiré du fichier.
"""
import configparser

# (section, clé du fichier, réglage de l'application, explication)
CHAMPS = (
    ("jira", "adresse", "url", "Adresse de Jira, par exemple https://jira.exemple.fr"),
    ("jira", "jeton", None, "Jeton d'accès personnel. Au prochain lancement, il sera chiffré par Windows puis retiré d'ici."),
    ("jira", "identifiant", "utilisateur", "Seulement si votre Jira n'accepte pas les jetons (le jeton est alors le mot de passe)"),
    ("jira", "projet", "projet", "Clé du projet"),
    ("conges", "lien", "lien_conges", "Lien SharePoint du classeur de congés"),
    ("conges", "dossier", "dossier_conges", "Dossier du classeur dans SharePoint, seulement si Excel ne le trouve pas"),
    ("conges", "fichier", "chemin_conges", "Ou chemin du classeur sur ce poste"),
    ("conges", "onglet", "prefixe_onglets", "Nom de l'onglet sans l'année : « Equipe » pour « Equipe 2026 »"),
    ("conges", "onglets_fixes", "onglets_fixes", "Ou onglets à toujours lire, séparés par des points-virgules : ils remplacent le choix selon la période"),
    ("conges", "colonne_nom", "colonne_nom", "Lettre de la colonne qui contient prénom et nom (vide : détection automatique)"),
    ("conges", "ligne_nom", "ligne_nom", "Numéro de la première ligne de noms (vide : détection automatique)"),
    ("conges", "codes_present", "present", "Codes de la grille, séparés par des espaces : présent, absent, demi-journée"),
    ("conges", "codes_absent", "absent", ""),
    ("conges", "codes_demi", "demi", ""),
    ("rapports", "dossier", "racine", "Dossier des rapports"),
)
ENTETE = """# Réglages de l'application Rapport Timesheet Jira.
# Complétez après le signe =, enregistrez, puis rechargez la page de l'application.
# Un champ laissé vide sera demandé dans la page.
"""


class ErreurReglages(Exception):
    pass


def lire(chemin):
    """{réglage: texte}, avec le jeton éventuel sous la clé None. Le fichier doit exister."""
    ini = configparser.ConfigParser(interpolation=None, delimiters=("=",), comment_prefixes=("#", ";"), strict=False)
    try:
        ini.read_string(chemin.read_text("utf-8-sig"))
    except (configparser.Error, UnicodeDecodeError) as e:
        ligne = getattr(e, "lineno", None) or next((n for n, _ in getattr(e, "errors", [])), None)
        raise ErreurReglages(f"Le fichier de réglages {chemin} est illisible" + (f" (ligne {ligne})" if ligne else "")
                             + ". Il n'a pas été modifié : corrigez-le, puis rechargez la page.")
    return {reglage: ini.get(section, cle, fallback="").strip().strip('"') for section, cle, reglage, _ in CHAMPS}


def ecrire(chemin, valeurs):
    lignes, courante = [ENTETE], None
    for section, cle, reglage, aide in CHAMPS:
        if section != courante:
            lignes.append(f"[{section}]")
            courante = section
        if aide:
            lignes.append(f"# {aide}")
        v = valeurs.get(reglage) or ""
        v = "; ".join(v) if isinstance(v, list) else str(v)
        lignes.append(f"{cle} = {' '.join(v.split())}".rstrip())
        lignes.append("")
    chemin.write_text("\n".join(lignes), "utf-8-sig")
