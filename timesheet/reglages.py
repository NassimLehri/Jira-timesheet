"""Fichier de réglages lisible et modifiable à la main (reglages.ini).

Il contient ce que l'application demanderait sinon à chaque lancement. Un champ vide est demandé
dans la page. Le jeton n'y reste jamais : il est chiffré par Windows puis retiré du fichier.
"""
import configparser
import os
import threading
import time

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


class Verrou:
    """Un seul écrivain à la fois, dans cette application comme dans une autre fenêtre. Réutilisable par le même fil."""

    def __init__(self, fichier):
        self.fichier, self.fil, self.niveau, self.ouvert = fichier, threading.RLock(), 0, None  # fichier() : chemin, ou None

    def __enter__(self):
        self.fil.acquire()
        self.niveau += 1
        chemin = self.fichier() if self.niveau == 1 else None
        if chemin:
            try:
                chemin.parent.mkdir(parents=True, exist_ok=True)
                self.ouvert = open(chemin, "a+b")
                self._systeme(True)
            except OSError:
                pass  # profil en lecture seule, ou autre fenêtre bloquée : mieux vaut continuer que s'arrêter

    def __exit__(self, *_):
        self.niveau -= 1
        if not self.niveau and self.ouvert:
            try:
                self._systeme(False)
            except OSError:
                pass
            self.ouvert.close()
            self.ouvert = None
        self.fil.release()

    def _systeme(self, prendre):
        if os.name == "nt":
            import msvcrt
            self.ouvert.seek(0)
            msvcrt.locking(self.ouvert.fileno(), msvcrt.LK_LOCK if prendre else msvcrt.LK_UNLCK, 1)  # attend 10 s au plus
        else:
            import fcntl
            fcntl.flock(self.ouvert, fcntl.LOCK_EX if prendre else fcntl.LOCK_UN)


def remplacer(chemin, texte, codage="utf-8"):
    """Écrit le fichier d'un seul coup : une lecture simultanée ou un arrêt brutal ne voit jamais un fichier à moitié écrit."""
    tmp = chemin.with_name(f"{chemin.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(texte, codage)
        for essai in range(20):
            try:
                return os.replace(tmp, chemin)
            except PermissionError:  # Windows : fichier ouvert un instant par un autre programme
                if essai == 19:
                    raise
                time.sleep(0.05)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def lire(chemin):
    """{réglage: texte}, avec le jeton éventuel sous la clé None. Le fichier doit exister."""
    ini = configparser.ConfigParser(interpolation=None, delimiters=("=",), comment_prefixes=("#", ";"), strict=False)
    try:
        texte = chemin.read_text("utf-8-sig")
        if not texte.strip():  # enregistrement en cours dans l'éditeur, ou contenu effacé par erreur : ne rien oublier pour autant
            raise ErreurReglages(f"Le fichier de réglages {chemin} est vide : vos réglages précédents restent utilisés. "
                                 "Supprimez-le pour que l'application le recrée.")
        ini.read_string(texte)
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
    remplacer(chemin, "\n".join(lignes), "utf-8-sig")
