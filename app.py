#!/usr/bin/env python3
"""Rapport Timesheet Jira : application locale. Lancement : python app.py [--demo]"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import traceback
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("Python 3.9 ou plus récent est nécessaire.")

from timesheet import calcul, coffre, reglages, semaine, service, sharepoint
from timesheet.calendrier import debut, instant_long, lundis_du_mois, maintenant, normaliser
from timesheet.conges import Classeur, ErreurConges, Presences, onglets_periode, prefixe_onglet
from timesheet.jira import ErreurJira, Jira

VERSION = "33"
ICI = Path(__file__).resolve().parent
# Hors du dossier de l'application : une mise à jour ne doit pas effacer les réglages.
CONFIG = (Path(os.environ.get("APPDATA") or Path.home() / ".config")) / "timesheet-jira" / "config.json"
ANCIENNE_CONFIG = ICI / "config.json"
DEPART = ICI / "reglages.ini"  # facultatif, livré avec l'application : intégré au premier lancement, puis supprimé
DEPLACE = "Rapports copiés ailleurs - à lire.txt"  # laissé dans un ancien dossier de rapports
REGLAGES = "reglages.ini"  # à côté de CONFIG, modifiable à la main
VIDE = {"url": "", "utilisateur": "", "jeton": "", "racine": str(sharepoint.dossier_documents() / "Timesheet Jira" / "Rapports"), "projet": "", "mois": "", "annee": "",
        "portee": "moi", "exclusions": "", "lien_conges": "", "dossier_conges": "", "correspondances": {}, "equipes": {}, "identifiants": {}, "structure": {},
        # Dernière lecture réussie du classeur, refaite au lancement suivant.
        "lecture_conges": "", "chemin_conges": "", "sans_conges": False, "onglets": [], "prefixe_onglets": "", "onglets_fixes": [], "colonne_nom": "", "ligne_nom": "", "legende": {},
        # Profil constaté dans Jira : {projet: {"admin": bool, "verifie": date}}, pour ce compte uniquement.
        "compte": "", "droits": {},
        # Empreintes de réglages de reglages.ini, pour voir s'ils y ont été changés à la main sans les recopier ici.
        "empreintes": {}}
# Réglages enregistrés dans reglages.ini : config.json ne les répète pas.
DANS_REGLAGES = {c[2] for c in reglages.CHAMPS} & set(VIDE) | {"legende"}
VALIDITE_DROITS = timedelta(days=30)
VALIDITE_SEMAINE = timedelta(minutes=5)
VALIDITE_COMPLETE = timedelta(hours=2)  # au-delà, tout est relu au lieu des seuls changements
TAILLE_MAX = 60 * 1024 * 1024
ERREURS = (service.ErreurRapport, ErreurJira, ErreurConges, ValueError, OSError)


class Application:
    """État d'une session. Le jeton Jira et la grille de congés restent en mémoire."""

    def __init__(self, demo=None):
        self.cle = secrets.token_urlsafe(24)
        # Lue au démarrage : la page et le programme sont toujours de la même version.
        self.page = (ICI / "timesheet" / "interface.html").read_text("utf-8")
        self.demo = demo
        self.jira = self.compte = self.classeur = None
        self.fichiers = {}
        self.assignes = None, {}
        self.lus, self.presences_lues = {}, None  # dernières lectures pour « Ma semaine », par personne
        self.verrou_semaine = threading.Lock()
        self.travail = {"etat": "repos"}
        self.verrou = threading.Lock()
        self.config = dict(VIDE)
        self.verrou_config = reglages.Verrou(lambda: None if self.demo else CONFIG.with_name("verrou"))  # la page envoie plusieurs demandes à la fois
        self.date_config, self.alerte_memoire, self.info_rapports = None, "", ""
        self.date_reglages, self.alerte_reglages = None, ""
        self.info_reglages = ""
        if demo:
            self.config.update(url=demo["url"], racine=str(ICI / "demo-rapports"))
        else:
            if CONFIG.exists():
                self._relire_config()
            elif ANCIENNE_CONFIG.exists():
                self._relire_config(ANCIENNE_CONFIG)
            self.config["prefixe_onglets"] = self.config["prefixe_onglets"] or self._prefixe(self.config["onglets"])
            self._relire_reglages()

    def _retenir(self, **valeurs):
        """Mémorise les réglages dans le profil de la personne. Le jeton n'y est écrit que chiffré par Windows."""
        with self.verrou_config:
            if not self.demo:
                self._relire_reglages()
            self.config.update(valeurs)
            if not self.demo:
                self._ecrire()

    def _completer(self, cle, ajouts):
        """Ajoute des entrées à un réglage qui est un dictionnaire, sans perdre celles qu'une autre demande vient d'y mettre."""
        with self.verrou_config:
            if not self.demo:
                self._relire_reglages()
            if not ajouts.items() <= self.config[cle].items():
                self._retenir(**{cle: {**self.config[cle], **ajouts}})
            return self.config[cle]

    @staticmethod
    def _date(fichier):
        """Date, taille et numéro : deux écritures très proches peuvent porter la même date sous Windows."""
        try:
            s = fichier.stat()
            return s.st_mtime_ns, s.st_size, s.st_ino
        except OSError:
            return None

    def _relire_config(self, fichier=None):
        """Reprend config.json s'il a changé depuis la dernière fois : une autre fenêtre de l'application a pu l'écrire."""
        fichier = fichier or CONFIG
        date = self._date(fichier)
        if date is None or date == self.date_config:
            return
        try:
            lu = json.loads(fichier.read_text("utf-8"))
            if not isinstance(lu, dict):
                raise ValueError
        except OSError:
            self.alerte_memoire = f"La mémoire de l'application n'a pas pu être lue ({fichier}). Fermez l'application puis relancez-la."
            return
        except ValueError:
            garde = fichier.with_name("config-illisible.json")
            try:
                os.replace(fichier, garde)
            except OSError:
                garde = fichier
            self.alerte_memoire = ("La mémoire de l'application était abîmée : le jeton et une partie des réglages sont à saisir de nouveau. "
                                   f"L'ancien fichier est gardé : {garde}")
            return
        self.config.update({k: lu[k] for k, v in VIDE.items() if isinstance(lu.get(k), type(v))})
        self.date_config = date

    def _ecrire(self):
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        interne = dict(self.config)
        if not self.alerte_reglages:  # un fichier que la personne est en train de corriger n'est pas écrasé
            ini = CONFIG.with_name(REGLAGES)
            reglages.ecrire(ini, {**self.config, **self.config["legende"]})
            self.date_reglages = self._date(ini)
            self.config["empreintes"] = self._empreintes(self.config)
            interne = {k: v for k, v in self.config.items() if k not in DANS_REGLAGES}
            if self.config["prefixe_onglets"] or self.config["onglets_fixes"]:
                del interne["onglets"]  # les onglets se déduisent alors de reglages.ini
        reglages.remplacer(CONFIG, json.dumps(interne, ensure_ascii=False, indent=2))
        self.date_config = self._date(CONFIG)

    @staticmethod
    def _empreintes(config):
        def empreinte(*cles):
            return hashlib.sha256("\n".join(config[c] for c in cles).encode()).hexdigest()[:16]
        return {"jira": empreinte("url", "utilisateur"), "lien": empreinte("lien_conges"), "chemin": empreinte("chemin_conges")}

    def _relire_reglages(self):
        """Reprend les réglages modifiés à la main ou par une autre fenêtre ; crée reglages.ini s'il manque."""
        with self.verrou_config:
            self._relire_config()
            self._relire_ini()

    def _relire_ini(self):
        ini = CONFIG.with_name(REGLAGES)
        date = self._date(ini)
        if date is None:
            self.alerte_reglages = ""
            try:
                self._ecrire()
            except OSError:
                pass  # profil en lecture seule : l'application reste utilisable sans mémoire
            return
        if date == self.date_reglages:
            return
        self.date_reglages, self.alerte_reglages = date, ""
        try:
            lu = reglages.lire(ini)
        except (reglages.ErreurReglages, OSError) as e:
            self.alerte_reglages = str(e)
            return
        jeton = lu.pop(None)
        legende = {k: v for k in ("present", "absent", "demi") if (v := lu.pop(k))}
        lu["url"] = lu["url"].rstrip("/")
        lu["projet"] = lu["projet"].upper()
        lu["racine"] = lu["racine"] or VIDE["racine"]
        lu["prefixe_onglets"] = prefixe_onglet(lu["prefixe_onglets"]) or lu["prefixe_onglets"]
        lu["onglets_fixes"] = self._liste(lu["onglets_fixes"])
        avant = dict(self.config)
        self.config.update(lu, legende=legende)
        connues, neuves = {**self._empreintes(avant), **avant["empreintes"]}, self._empreintes(self.config)
        if neuves["jira"] != connues["jira"]:
            self.config.update(jeton="", compte="", droits={})
        if lu["lien_conges"] and neuves["lien"] != connues["lien"]:
            self.config["lecture_conges"] = self._lecture_sharepoint()
        elif lu["chemin_conges"] and neuves["chemin"] != connues["chemin"]:
            self.config["lecture_conges"] = "classeur_chemin"
        if jeton and not lu["url"]:
            self.alerte_reglages = "Le fichier de réglages contient un jeton mais pas l'adresse de Jira : complétez-la."
        elif jeton:
            try:
                if not coffre.disponible():
                    raise OSError
                self.config["jeton"] = coffre.chiffrer(jeton, lu["url"])
            except OSError:
                self.alerte_reglages = ("Le jeton du fichier de réglages n'a pas pu être chiffré sur ce poste : retirez-le du fichier "
                                        "et saisissez-le dans la page.")
        if self.config != avant or jeton:
            self._ecrire()

    @staticmethod
    def _liste(texte):
        return [m.strip() for m in texte.split(";") if m.strip()]

    @staticmethod
    def _lecture_sharepoint():
        return "sharepoint_excel" if sharepoint.excel_possible() else "sharepoint_navigateur"

    def _integrer_depart(self):
        """Verse le reglages.ini livré avec l'application dans celui de la personne, puis le supprime : il n'en reste qu'un.
        Les réglages déjà remplis par la personne l'emportent."""
        self.info_reglages = ""
        if self.alerte_reglages:
            return
        try:
            lu = reglages.lire(DEPART)
        except OSError:
            return
        except reglages.ErreurReglages as e:
            self.info_reglages = str(e)
            return
        if lu.pop(None):
            self.info_reglages = f"Un jeton est écrit dans {DEPART} : retirez-le de ce fichier et saisissez-le dans la page."
            return
        legende = {k: v for k in ("present", "absent", "demi") if (v := lu.pop(k))}
        lu["onglets_fixes"] = self._liste(lu["onglets_fixes"])
        lu["url"], lu["projet"] = lu["url"].rstrip("/"), lu["projet"].upper()
        lu["prefixe_onglets"] = prefixe_onglet(lu["prefixe_onglets"]) or lu["prefixe_onglets"]
        ignores = [v for k, v in lu.items() if isinstance(v, str) and v and self.config[k] not in (VIDE[k], "", v)]
        if self.config["prefixe_onglets"]:
            lu["onglets_fixes"] = []
        neufs = {k: v for k, v in lu.items() if v and self.config[k] in (VIDE[k], "", [])}
        if {**legende, **self.config["legende"]} != self.config["legende"]:
            neufs["legende"] = {**legende, **self.config["legende"]}
        if "lien_conges" in neufs and not self.config["lecture_conges"]:
            neufs["lecture_conges"] = self._lecture_sharepoint()
        self.config.update(neufs)
        try:
            self._ecrire()
            DEPART.unlink()  # seulement une fois les valeurs enregistrées
        except OSError:
            return
        if ignores:
            self.info_reglages = f"Vos réglages ont été gardés ; valeurs livrées non reprises : {', '.join(ignores)}."

    def _ranger_rapports(self):
        """Des rapports rangés dans le dossier de l'application disparaîtraient avec lui à la mise à jour suivante : ils sont copiés
        dans le dossier habituel. Rien n'est effacé ni remplacé."""
        nouveau, racine = Path(VIDE["racine"]), ICI / self.config["racine"]  # un chemin absolu reste tel quel

        def application(p):
            return p == ICI or (p / "app.py").is_file() and (p / "timesheet" / "service.py").is_file()
        dedans = any(application(p) for p in (racine, *racine.parents))
        if application(nouveau) or not dedans and racine != nouveau:
            return  # dossier choisi par la personne
        ancien = racine if dedans else ICI / "Rapports"  # remis en place après une mise à jour, par exemple
        copies, differents = 0, []
        try:
            if ancien.is_dir() and not (ancien / DEPLACE).exists():
                base = ancien / "Timesheet" if application(ancien) else ancien
                for f in sorted(x for x in base.rglob("*") if x.is_file()):
                    cible = nouveau / f.relative_to(ancien)
                    if cible.exists():
                        if cible.read_bytes() != f.read_bytes():
                            differents.append(str(f.relative_to(ancien)))
                        continue
                    cible.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cible.with_name(cible.name + ".tmp")
                    shutil.copy2(f, tmp)
                    os.replace(tmp, cible)
                    copies += 1
                if copies or differents:
                    if ancien != ICI:
                        (ancien / DEPLACE).write_text(
                            f"Les rapports de ce dossier ont été copiés dans :\n{nouveau}\n\nL'application n'utilise plus ce dossier-ci.\n"
                            + ("\nFichiers non copiés, car une version différente existait déjà là-bas :\n" + "\n".join(differents) + "\n" if differents else ""), "utf-8-sig")
            if dedans:
                self._retenir(racine=str(nouveau))
        except OSError as e:
            self.info_rapports = (f"Vos rapports sont encore dans le dossier de l'application ({ancien}) : la copie vers {nouveau} a échoué ({e}). "
                                  "Gardez-les de côté avant toute mise à jour.")
            return
        if copies or differents:
            self.info_rapports = f"Vos rapports sont maintenant dans {nouveau}, à l'abri des mises à jour : {copies} fichier(s) copié(s) depuis {ancien}."
            if differents:
                self.info_rapports += (f" {len(differents)} fichier(s) différent(s) y existai(en)t déjà et n'ont pas été remplacés, à comparer : "
                                       + ", ".join(differents[:5]) + ("…" if len(differents) > 5 else "") + ".")

    @staticmethod
    def _chemin_reglages():
        # Le Python du Microsoft Store redirige AppData : realpath donne l'emplacement visible par le Bloc-notes.
        return os.path.realpath(CONFIG.with_name(REGLAGES))

    def ouvrir_reglages(self, _):
        """Ouvre reglages.ini dans l'éditeur de texte du poste, si possible."""
        if self.demo:
            raise ValueError("La démonstration n'a pas de fichier de réglages.")
        self._relire_reglages()
        ini = self._chemin_reglages()
        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", ini])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-t", ini])
        return {"ouvert": sys.platform in ("win32", "darwin")}

    def _projets(self, racine):
        try:
            texte = (Path(racine) / "contexte-equipes.yaml").read_text("utf-8")
            return sorted(set(re.findall(r"(?m)^\s*(?:-\s*)?projet:\s*[\"']?([A-Z][A-Z0-9_]+)", texte)))
        except (OSError, UnicodeDecodeError):
            return []

    def initial(self, _):
        with self.verrou_config:
            return self._initial()

    def _initial(self):
        if not self.demo:
            self._relire_reglages()
            self._integrer_depart()
            self._ranger_rapports()
        visible = {k: v for k, v in self.config.items() if k != "jeton"}
        return {**visible, "version": VERSION, "reglages": "" if self.demo else self._chemin_reglages(),
                "alerte_reglages": " ".join(filter(None, [self.alerte_reglages, self.info_reglages])), "information": " ".join(filter(None, [self.alerte_memoire, self.info_rapports])), "jeton_memorise": bool(self.config["jeton"]), "peut_memoriser": coffre.disponible() and not self.demo,
                "projets": self._projets(self.config["racine"]), "demo": self.demo,
                "excel": sharepoint.excel_possible()}

    def connexion(self, q):
        url, jeton, utilisateur = q["url"].strip().rstrip("/"), q["jeton"].strip(), q.get("utilisateur", "").strip()
        memorise = not jeton and self.config["jeton"]
        if memorise:
            if (url, utilisateur) != (self.config["url"], self.config["utilisateur"]):
                raise ErreurJira("L'adresse ou l'identifiant a changé : saisissez de nouveau le jeton.")
            try:
                jeton = coffre.dechiffrer(self.config["jeton"], url)
            except (OSError, ValueError):
                self._retenir(jeton="")
                raise ErreurJira("Le jeton mémorisé n'est plus lisible sur cette session Windows : saisissez-le de nouveau.")
        client = Jira(url, jeton, utilisateur)
        compte = client.moi()
        self.jira, self.compte = client, compte
        coffre_ok, alerte = self.config["jeton"] if memorise else "", ""
        if q.get("memoriser") and not memorise and coffre.disponible() and not self.demo:
            try:
                coffre_ok = coffre.chiffrer(jeton, client.url)
            except OSError:
                alerte = "Windows n'a pas pu protéger le jeton : il n'est pas mémorisé."
        ident = min(compte["ids"])
        with self.verrou_config:
            if not self.demo:
                self._relire_reglages()
            meme = (client.url, ident) == (self.config["url"], self.config["compte"])
            self._retenir(url=client.url, utilisateur=utilisateur, jeton=coffre_ok, compte=ident,
                          **({} if meme else {"droits": {}, "equipes": {}, "identifiants": {}, "structure": {}}))
        self.alerte_memoire = ""
        return {"nom": compte["nom"], "memorise": bool(coffre_ok), "alerte": alerte}

    def oublier(self, _):
        self.jira, self.assignes = None, (None, {})
        with self.verrou_config:
            self._retenir(**VIDE)
            self.alerte_reglages = self.alerte_memoire = ""
            self._ecrire() if not self.demo else None
        return {}

    def classeur_chemin(self, q):
        chemin = q["chemin"].strip().strip('"')
        if re.match(r"https?:", chemin):
            raise ErreurConges("Collez ce lien dans le champ « Lien SharePoint ».")
        p = Path(chemin).expanduser()
        if p.suffix.lower() not in (".xlsx", ".xlsm") or not p.is_file():
            raise ErreurConges("Fichier .xlsx ou .xlsm introuvable à cet emplacement.")
        res = self.classeur_octets(p.read_bytes(), p.name)
        self._retenir(lecture_conges="classeur_chemin", chemin_conges=str(p))
        return res

    def classeur_envoye(self, donnees, nom):
        """Fichier choisi dans le navigateur : son emplacement est inconnu, il ne peut pas être relu seul."""
        res = self.classeur_octets(donnees, nom)
        self._retenir(lecture_conges="")
        return res

    def _sharepoint(self, q, lire, action):
        dossier = str(q.get("dossier", "")).strip()
        lien = sharepoint.Lien(q["lien"], dossier).url
        donnees, nom, origine = lire(lien)
        res = self.classeur_octets(donnees, nom)
        self.classeur.lecture = f"lu dans SharePoint le {instant_long(maintenant(), True)}"
        self._retenir(lien_conges=lien, dossier_conges=dossier, lecture_conges=action)
        return {**res, "origine": origine}

    def sharepoint_excel(self, q):
        res = self._sharepoint(q, lambda l: sharepoint.lire_par_excel(l, q.get("dossier", "")), "sharepoint_excel")
        # La copie est écrite par Excel : sa date interne ne prouve pas la dernière modification réelle.
        self.classeur.modifie = None
        return res

    def sharepoint_navigateur(self, q):
        return self._sharepoint(q, sharepoint.lire_par_navigateur, "sharepoint_navigateur")

    def classeur_octets(self, donnees, nom):
        self.classeur = Classeur(donnees, nom)
        return {"nom": nom, "onglets": self.classeur.onglets}

    def _presences(self, q):
        if not self.classeur:
            raise ErreurConges("Choisissez d'abord le fichier de congés.")
        if not q.get("onglets"):
            raise ErreurConges("Sélectionnez au moins un onglet.")
        legende = {k: q["legende"].get(k, "").split() for k in ("present", "absent", "demi")}
        noms = {str(k): str(v) for k, v in (q.get("correspondances") or {}).items() if v}
        return Presences(self.classeur, q["onglets"], legende, noms, q.get("colonne", ""), q.get("ligne", ""))

    def droits(self, q):
        """Le compte connecté peut-il voir toute l'équipe sur ce projet ? forcer : redemander à Jira."""
        projet = q.get("projet", "").strip().upper()
        erreur = ""
        if self.jira and re.fullmatch(r"[A-Z][A-Z0-9_]+", projet):
            try:
                self._est_admin(projet, bool(q.get("forcer")))
            except ErreurJira as e:
                erreur = str(e)
        connu = self.config["droits"].get(projet) or {}
        date = self._date_droits(connu)
        return {"admin": connu.get("admin") if date else None, "verifie": instant_long(date, True) if date else "",
                "erreur": erreur, "connecte": bool(self.jira)}

    @staticmethod
    def _date_droits(connu):
        try:
            return datetime.fromisoformat(connu["verifie"]) if isinstance(connu["admin"], bool) else None
        except (KeyError, TypeError, ValueError):
            return None

    def _est_admin(self, projet, forcer=False):
        """Profil conservé s'il a moins de VALIDITE_DROITS, sinon demandé à Jira puis conservé."""
        connu = self.config["droits"].get(projet) or {}
        date = self._date_droits(connu)
        if date and not forcer and timedelta(0) <= maintenant() - date < VALIDITE_DROITS:
            return connu["admin"]
        admin = self.jira.administre(projet)
        self._completer("droits", {projet: {"admin": admin, "verifie": maintenant().isoformat()}})
        return admin

    def _exiger_admin(self, projet, quoi="« Toute l'équipe » est réservé"):
        if not self._est_admin(projet):
            raise ErreurJira(f"{quoi} aux administrateurs du projet {projet} dans Jira.")

    def _personnes(self, q):
        """Personnes assignées dans Jira sur la période, hors exclusions ; None si le périmètre est incomplet."""
        projet = q.get("projet", "").strip().upper()
        if not (self.jira and re.fullmatch(r"[A-Z][A-Z0-9_]+", projet) and q.get("mois") and q.get("annee")):
            return None
        if q.get("portee") != "equipe":
            return [self.compte["nom"]]
        self._exiger_admin(projet)
        lundi = debut(lundis_du_mois(int(q["annee"]), int(q["mois"]))[0])
        cle = (self.jira, projet, lundi)
        if self.assignes[0] != cle:
            tickets, _ = self.jira.chercher(
                f'project = "{projet}" AND assignee is not EMPTY AND updated >= "{lundi - calcul.FENETRE:%Y-%m-%d %H:%M}" '
                "ORDER BY key ASC", ["assignee"], lot=500)
            qui = [t["fields"].get("assignee") or {} for t in tickets]
            self.assignes = cle, {a["displayName"]: a.get("key") or a.get("name") or "" for a in qui if a.get("displayName")}
        exclusions = calcul.Exclusions(q.get("exclusions", ""))
        return sorted((n for n, i in self.assignes[1].items()
                       if exclusions.limite(calcul.Segment(lundi, calcul.FIN, i, n)) > lundi), key=normaliser)

    def onglets(self, q):
        """Onglets à lire pour la période ; None si elle est incomplète ou le classeur pas encore lu."""
        if not (self.classeur and q.get("mois") and q.get("annee")):
            return {"onglets": None, "manquants": [], "prefixe": ""}
        fixes = self.config["onglets_fixes"]
        if fixes:
            noms = {normaliser(n): n for n in self.classeur.onglets}
            return {"onglets": [noms[normaliser(f)] for f in fixes if normaliser(f) in noms],
                    "manquants": [f for f in fixes if normaliser(f) not in noms], "prefixe": ""}
        prefixe = self.config["prefixe_onglets"] or self._prefixe(self.config["onglets"])
        return onglets_periode(self.classeur.onglets, int(q["annee"]), int(q["mois"]), prefixe)

    def choix_onglets(self, q):
        """Enregistre la règle : toujours ces onglets, ou « nom + année » selon la période."""
        nom = q.get("nom", "").strip()
        self._retenir(onglets_fixes=[str(o) for o in q.get("fixes", [])], prefixe_onglets=prefixe_onglet(nom) or nom)
        return {"nom": self.config["prefixe_onglets"]}

    @staticmethod
    def _prefixe(onglets):
        """Partie commune des onglets choisis, sans l'année ; vide s'ils diffèrent."""
        prefixes = {normaliser(p): p for p in map(prefixe_onglet, onglets)}
        return next(iter(prefixes.values())) if len(prefixes) == 1 else ""

    def grille(self, q):
        presences = self._presences(q)
        choisis = [str(o) for o in q["onglets"]]
        self._retenir(onglets=choisis, colonne_nom=q.get("colonne", "").strip().upper(), ligne_nom=q.get("ligne", "").strip(), prefixe_onglets=self.config["prefixe_onglets"] or ("" if self.config["onglets_fixes"] else self._prefixe(choisis)),
                      legende={str(k): str(v) for k, v in q["legende"].items()})
        return {**presences.apercu(self._personnes(q), [self.compte["nom"]] if self.compte else []), "nom_onglet": self.config["prefixe_onglets"]}

    def _demande(self, q):
        equipe = q.get("portee") == "equipe"
        racine = Path(q["racine"].strip().strip('"')).expanduser()
        if not racine.is_absolute():
            racine = Path(VIDE["racine"]).parent / racine
        d = service.Demande(q["projet"], int(q["annee"]), int(q["mois"]), racine,
                            q.get("exclusions", "") if equipe else "", compte=None if equipe else self.compte,
                            corrections=q.get("corrections") or {})
        if equipe:
            self._exiger_admin(d.projet)
        self._retenir(racine=str(racine), projet=d.projet, mois=str(d.mois), annee=str(d.annee), exclusions=q.get("exclusions", ""),
                      portee="equipe" if equipe else "moi",
                      correspondances={str(k): str(v) for k, v in (q.get("correspondances") or {}).items()})
        return d

    def semaines(self, q):
        if not self.jira:
            raise ErreurJira("Connectez-vous d'abord à Jira.")
        d = self._demande(q)
        nom = self.jira.projet(d.projet)
        return {"projet": nom, "dossier": str(d.dossier), "semaines": service.etat_semaines(d, maintenant())["semaines"]}

    def semaine(self, q):
        """Tickets du compte connecté, ou d'une autre personne pour un administrateur, jour par jour. Rien n'est écrit."""
        projet, lundi, ici = self._semaine_demandee(q)
        client, compte, qui = self.jira, self.compte, str(q.get("personne") or "")
        autre = bool(qui) and qui not in compte["ids"]
        if autre:
            self._exiger_admin(projet, "La semaine d'une autre personne est réservée")
        with self.verrou_semaine:
            seuil = min(ici, debut(lundi + timedelta(7))) - calcul.FENETRE - timedelta(1)
            l = self._lire_semaine(projet, seuil, qui if autre else "", ici, q)
            if autre:
                equipe = self._retenir_equipe(projet, {i: n for i, n in semaine.personnes(list(l["bruts"].values()), debut(lundi)).items()
                                                       if i not in self.compte["ids"]})
                if qui not in equipe:
                    raise ValueError("Cette personne n'a aucun ticket récent dans ce projet. Choisissez-en une autre dans la liste.")
                compte = {"nom": equipe[qui], "ids": {qui, self.config["identifiants"].get(qui) or qui}}
                regles = q.get("exclusions", "")
                if calcul.Exclusions(regles).limite(calcul.Segment(debut(lundi), calcul.FIN, qui, equipe[qui])) <= debut(lundi):
                    regles = ""
            try:
                presences, souci = self._presences_semaine(q, lundi), ""
            except ErreurConges as e:
                presences, souci = None, str(e)
            res = semaine.vue(client, projet, compte, lundi, ici, list(l["bruts"].values()), l["complet"], l["champs"], l["cats"], presences,
                              regles if autre else "", l["epics"])
        sans = bool(q.get("sans_conges", self.config["sans_conges"]))
        if (self.config["projet"], self.config["sans_conges"]) != (projet, sans):
            self._retenir(projet=projet, sans_conges=sans)
        # Une personne exclue du rapport reste consultable ici ; seule une date de départ en cours de semaine est appliquée.
        return {**res, "souci_conges": souci, "lu": f"{l['quand']:%H:%M}", "autre": compte["nom"] if autre else ""}

    def _lire_semaine(self, projet, seuil, qui, ici, q):
        """Tickets depuis le seuil pour la personne (vide : le compte connecté), en ne demandant à Jira que ce qui manque."""
        client = self.jira
        if self.lus.get("source") != (client, projet) or q.get("forcer"):
            self.lus = {"source": (client, projet)}
        # Une lecture de tout le projet, si elle existe déjà, vaut pour chaque personne.
        l = next((x for x in (self.lus.get("*"), self.lus.get(qui)) if x and x["seuil"] <= seuil), self.lus.get(qui))
        if l and ici - l["complet_le"] > VALIDITE_COMPLETE:
            l = None
        if l and l["seuil"] <= seuil and not q.get("actualiser") and ici - l["quand"] <= VALIDITE_SEMAINE:
            return l
        champs, cats = self._structure(client, bool(q.get("forcer")))
        if l:
            # Cinq minutes de marge pour l'indexation de Jira.
            minutes = max(0, int((ici - l["quand"]).total_seconds() // 60)) + 5
            try:
                bruts, complet = semaine.lire(client, projet, champs, min(seuil, l["seuil"]), l["jql"], (l["seuil"], minutes))
            except ErreurJira as e:
                if "400" not in str(e):
                    raise  # recherche partielle refusée par cette instance : lecture complète ci-dessous
            else:
                l["bruts"].update((b["key"], b) for b in bruts)
                l.update(seuil=min(seuil, l["seuil"]), quand=ici, complet=l["complet"] and complet)
                return l
        login = self.config["identifiants"].get(qui, "")
        if qui and not login and (login := client.login(qui)):  # plus aucun ticket à son nom : identifiant demandé une seule fois
            self._completer("identifiants", {qui: login})
        # Sans identifiant utilisable dans une recherche, tout le projet est lu.
        jql = "currentUser()" if not qui else json.dumps(login, ensure_ascii=False) if login else None
        bruts, complet = semaine.lire(client, projet, champs, seuil, jql)
        if qui and jql and not bruts:
            jql = None
            bruts, complet = semaine.lire(client, projet, champs, seuil, None)
        if not bruts:
            client.projet(projet)  # une clé erronée donne une erreur claire plutôt qu'une semaine vide
        l = {"seuil": seuil, "quand": ici, "complet_le": ici, "bruts": {b["key"]: b for b in bruts}, "complet": complet, "jql": jql,
             "champs": champs, "cats": cats, "epics": semaine.Epics(client)}
        self.lus[qui if jql else "*"] = l
        return l

    def _structure(self, client, forcer=False):
        """Champs et catégories de statuts de ce Jira. Ils changent rarement : conservés comme le profil, sauf « Relire Jira »."""
        connue = self.config["structure"]
        try:
            lue = datetime.fromisoformat(connue["verifie"])
        except (KeyError, TypeError, ValueError):
            lue = None
        if not forcer and lue and timedelta(0) <= maintenant() - lue < VALIDITE_DROITS and connue.get("champs") and connue.get("cats"):
            return connue["champs"], connue["cats"]
        with ThreadPoolExecutor(1) as fil:
            cats = fil.submit(semaine.categories, client)
            champs, cats = client.champs(), cats.result()
        self._retenir(structure={"champs": champs, "cats": cats, "verifie": maintenant().isoformat()})
        return champs, cats

    def _semaine_demandee(self, q):
        projet = q.get("projet", "").strip().upper()
        if not self.jira:
            raise ErreurJira("Connectez-vous d'abord à Jira.")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]+", projet):
            raise ErreurJira("Indiquez la clé du projet dans les réglages.")
        ici = maintenant()
        jour = date.fromisoformat(q["lundi"]) if q.get("lundi") else ici.date()
        lundi = jour - timedelta(jour.weekday())
        if debut(lundi) > ici:
            raise ValueError("Cette semaine n'a pas encore commencé.")
        return projet, lundi, ici

    def _retenir_equipe(self, projet, personnes):
        """Complète la liste mémorisée pour ce projet et la renvoie : {identifiant: nom}."""
        with self.verrou_config:
            if not self.demo:
                self._relire_reglages()
            toutes = {**(self.config["equipes"].get(projet) or {}), **personnes}
            if toutes:
                self._completer("equipes", {projet: toutes})
            return toutes

    def equipe(self, q):
        """Personnes dont un administrateur du projet peut voir la semaine, avec leur situation dans le rapport d'équipe."""
        projet, lundi, _ = self._semaine_demandee(q)
        self._exiger_admin(projet, "La semaine d'une autre personne est réservée")
        souci = ""
        if not q.get("connues"):
            fil = ThreadPoolExecutor(1)
            reattribues = fil.submit(semaine.reattribues, self.jira, projet, debut(lundi))
            fil.shutdown(wait=False)
            # Assignés actuels, sans historique, et en même temps personnes dont les tickets ont été réattribués depuis.
            try:
                tickets, _ = self.jira.chercher(
                    f'project = "{projet}" AND assignee is not EMPTY AND updated >= "{debut(lundi) - calcul.FENETRE:%Y-%m-%d %H:%M}" '
                    "ORDER BY key ASC", ["assignee"], lot=500)
            except ErreurJira as e:
                if not self._retenir_equipe(projet, {}):
                    raise
                tickets, souci = [], str(e)  # la liste mémorisée reste utilisable
            qui = [t["fields"].get("assignee") or {} for t in tickets]
            self._retenir_equipe(projet, {i: a.get("displayName") or i for a in qui if (i := a.get("key") or a.get("name"))
                                          and i not in self.compte["ids"]})
            logins = {a["key"]: a["name"] for a in qui if a.get("key") and a.get("name")}
            self._completer("identifiants", logins)
            if not souci:
                try:
                    anciens = semaine.anciens(reattribues.result(), debut(lundi), self.config["identifiants"])
                    self._retenir_equipe(projet, {i: n for i, n in anciens.items() if i not in self.compte["ids"]})
                except ErreurJira as e:
                    souci = str(e)
        regles, res = calcul.Exclusions(q.get("exclusions", "")), []
        gens = {i: n for i, n in self._retenir_equipe(projet, {}).items() if i not in self.compte["ids"]}
        gens[min(self.compte["ids"])] = self.compte["nom"]
        noms = [normaliser(n) for n in gens.values()]
        for i, n in sorted(gens.items(), key=lambda x: normaliser(x[1])):
            unique, limite = noms.count(normaliser(n)) == 1, regles.limite(calcul.Segment(debut(lundi), calcul.FIN, i, n))
            res.append({"id": i, "nom": n if unique else f"{n} ({i})", "regle": n if unique else i, "alias": [i, n],
                        "moi": i in self.compte["ids"], "exclu": limite <= debut(lundi),
                        "depart": f"{limite:%d/%m/%Y}" if debut(lundi) < limite < calcul.FIN else ""})
        return {"personnes": res, "souci": souci}

    def _presences_semaine(self, q, lundi):
        if not self.classeur or q.get("sans_conges"):
            return None
        onglets = self.onglets({"annee": lundi.year, "mois": lundi.month})["onglets"]
        if not onglets:
            return None
        cle = (id(self.classeur), json.dumps([onglets, q.get("legende"), q.get("correspondances"), q.get("colonne"), q.get("ligne")]))
        if not self.presences_lues or self.presences_lues[0] != cle:
            self.presences_lues = cle, self._presences({**q, "onglets": onglets})
        return self.presences_lues[1]

    def generer(self, q):
        if not self.jira:
            raise ErreurJira("Connectez-vous d'abord à Jira.")
        d, client = self._demande(q), self.jira
        if q.get("sans_conges"):
            d.motif_sans_conges = " ".join(q.get("motif_sans_conges", "").split())
        else:
            d.presences = self._presences(q)
        with self.verrou:
            if self.travail["etat"] == "encours":
                raise service.ErreurRapport("Une génération est déjà en cours.")
            self.travail = {"etat": "encours", "message": "Démarrage…"}
        threading.Thread(target=self._executer, args=(d, client), daemon=True).start()
        return self.travail

    def _executer(self, d, client):
        def progres(texte):
            self.travail = {"etat": "encours", "message": texte}
        try:
            res = service.generer(d, client, maintenant(), progres)
            self.fichiers[d.html.name] = d.html
            vus = res.pop("personnes")
            if not d.compte:  # toute personne du rapport d'équipe est proposée dans les semaines
                self._retenir_equipe(d.projet, {i: n for i, n in vus.items() if i not in self.compte["ids"]})
            self.travail = {"etat": "fini", "resultat": {**res, "nom_html": d.html.name}}
        except ERREURS as e:
            self.travail = {"etat": "erreur", "message": str(e)}
        except Exception as e:  # le fil ne doit pas mourir en silence
            traceback.print_exc()
            self.travail = {"etat": "erreur", "message": f"Erreur inattendue ({type(e).__name__}: {e}). Aucun détail secret n'est "
                            "journalisé ; voir la fenêtre de lancement."}

    def suivi(self, _):
        return self.travail


ROUTES = {"initial", "semaine", "equipe", "ouvrir_reglages", "connexion", "droits", "oublier", "classeur_chemin", "sharepoint_excel", "sharepoint_navigateur", "onglets", "choix_onglets", "grille", "semaines", "generer", "suivi"}


class Requete(BaseHTTPRequestHandler):
    app = None

    def log_message(self, *a):
        pass

    def _envoyer(self, code, corps, type_, **entetes):
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        for k, v in {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                     "Referrer-Policy": "no-referrer", **entetes}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(corps)

    def _json(self, code, objet):
        self._envoyer(code, json.dumps(objet, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _hote_valide(self):
        port = self.server.server_address[1]
        if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return True
        self._json(403, {"erreur": "Hôte refusé."})
        return False

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # page fermée ou rechargée avant la réponse

    def do_GET(self):
        if not self._hote_valide():
            return
        chemin = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if chemin == "/":
            page = self.app.page.replace("__CLE__", self.app.cle)
            return self._envoyer(200, page.encode(), "text/html; charset=utf-8", Content_Security_Policy=
                                 "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")
        f = self.app.fichiers.get(chemin.removeprefix("/rapport/"))
        if chemin.startswith("/rapport/") and f and f.exists():
            try:
                contenu = f.read_bytes()
            except OSError as e:
                return self._json(500, {"erreur": f"Le rapport n'a pas pu être lu : {e}"})
            type_ = "text/html" if f.suffix == ".html" else "text/plain"
            # Origine isolée : un rapport ne peut pas appeler l'application.
            return self._envoyer(200, contenu, type_ + "; charset=utf-8", Content_Security_Policy=
                                 "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-modals")
        self._json(404, {"erreur": "Page introuvable."})

    def do_POST(self):
        if not self._hote_valide():
            return
        if not secrets.compare_digest(self.headers.get("X-Cle", "").encode(), self.app.cle.encode()):
            return self._json(403, {"erreur": "Session expirée : rechargez la page."})
        taille = int(self.headers.get("Content-Length", 0))
        if taille > TAILLE_MAX:
            self.close_connection = True
            return self._json(413, {"erreur": "Fichier trop volumineux (60 Mo maximum)."})
        self._json(*self._executer(self.path.removeprefix("/api/"), self.rfile.read(taille)))

    def _executer(self, action, corps):
        """(code, réponse). Toute erreur, même imprévue, est expliquée à la page."""
        try:
            if action == "classeur":
                return 200, self.app.classeur_envoye(corps, urllib.parse.unquote(self.headers.get("X-Nom", "classeur")))
            if action not in ROUTES:
                return 404, {"erreur": "Action inconnue."}
            return 200, getattr(self.app, action)(json.loads(corps or b"{}"))
        except ERREURS as e:
            return 400, {"erreur": str(e)}
        except Exception as e:
            traceback.print_exc()
            return 500, {"erreur": f"Erreur imprévue dans l'application ({type(e).__name__}). Vous pouvez réessayer. Si elle revient, "
                         "le détail est affiché dans la fenêtre noire de lancement."}


class Serveur(ThreadingHTTPServer):
    # Sous Windows, SO_REUSEADDR laisserait deux applications partager le même port.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def creer_serveur(port=0, demo=None):
    app = Application(demo)
    serveur = Serveur(("127.0.0.1", port), type("R", (Requete,), {"app": app}))
    return serveur, app


def main():
    p = argparse.ArgumentParser(description="Rapport Timesheet Jira (application locale, lecture seule sur Jira)")
    p.add_argument("--demo", action="store_true", help="utiliser un Jira fictif, sans accès réseau")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--sans-navigateur", action="store_true")
    p.add_argument("--reglages", action="store_true", help="ouvrir le fichier de réglages, sans lancer l'application")
    a = p.parse_args()
    if a.reglages:
        app = Application()
        app.initial({})
        app.ouvrir_reglages({})
        print(f"Fichier de réglages : {app._chemin_reglages()}")
        return
    infos = None
    if a.demo:
        import demo
        infos = demo.demarrer()
    try:
        serveur, _ = creer_serveur(a.port, infos)
    except OSError:
        print("Une autre fenêtre de l'application est déjà ouverte : fermez-la si elle ne sert plus.")
        serveur, _ = creer_serveur(0, infos)
    adresse = f"http://127.0.0.1:{serveur.server_address[1]}/"
    print(f"Rapport Timesheet, version {VERSION} : {adresse}\nGardez cette fenêtre ouverte ; Ctrl+C pour arrêter.", flush=True)
    if not a.sans_navigateur:
        webbrowser.open(adresse)
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
