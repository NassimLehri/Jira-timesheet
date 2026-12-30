"""Client Jira Data Center / Server (API REST v2), strictement en lecture.

Seules des requêtes GET sont émises. Le jeton reste en mémoire et n'apparaît
dans aucun message.
"""
import base64
import gzip
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .calendrier import normaliser

LOCAUX = ("127.0.0.1", "localhost")
SIMULTANEES = 4  # requêtes en parallèle : assez pour gagner du temps, sans surcharger Jira


class ErreurJira(Exception):
    pass


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    # urllib renverrait l'en-tête Authorization à l'hôte cible.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hote = urllib.parse.urlsplit(newurl).netloc
        raise ErreurJira(f"Jira redirige vers « {hote} » au lieu de répondre : page de connexion (SSO), "
                         "VPN inactif ou adresse incomplète. Le jeton n'a pas été transmis à cet hôte.")


class Jira:
    def __init__(self, url, jeton, utilisateur="", pause=1.0):
        self.url = url.strip().rstrip("/")
        parties = urllib.parse.urlsplit(self.url)
        local = parties.hostname in LOCAUX
        if parties.scheme != "https" and not (parties.scheme == "http" and local):
            raise ErreurJira("L'adresse Jira doit commencer par https://")
        if not parties.hostname or parties.query or parties.username:
            raise ErreurJira("Adresse Jira invalide.")
        if not jeton:
            raise ErreurJira("Jeton d'accès manquant.")
        if not (jeton + utilisateur).isprintable():
            raise ErreurJira("Le jeton contient des caractères invalides.")
        if utilisateur:
            self._auth = "Basic " + base64.b64encode(f"{utilisateur}:{jeton}".encode()).decode()
        else:
            if not jeton.isascii():
                raise ErreurJira("Le jeton contient des caractères invalides.")
            self._auth = "Bearer " + jeton
        self._pause = pause
        contexte = ssl.create_default_context()  # sous Windows : magasin de certificats du poste
        if os.environ.get("JIRA_CA"):
            contexte.load_verify_locations(os.environ["JIRA_CA"])
        gestionnaires = [_SansRedirection(), urllib.request.HTTPSHandler(context=contexte)]
        if local:
            gestionnaires.append(urllib.request.ProxyHandler({}))
        self._ouvrir = urllib.request.build_opener(*gestionnaires).open
        self._champs = None

    def get(self, chemin, **params):
        url = f"{self.url}/rest/api/2/{chemin}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": self._auth, "Accept": "application/json",
                                                   "Accept-Encoding": "gzip"})
        for essai in range(4):
            try:
                with self._ouvrir(req, timeout=90) as rep:
                    corps = rep.read()
                    if rep.headers.get("Content-Encoding", "").lower() == "gzip":
                        corps = gzip.decompress(corps)
                try:
                    return json.loads(corps)
                except ValueError:
                    raise ErreurJira("Jira a répondu autre chose que du JSON (page de connexion ou proxy ?).")
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and essai < 3:
                    attente = e.headers.get("Retry-After", "")
                    time.sleep(min(int(attente), 60) if attente.isdigit() else self._pause * 2 ** essai)
                    continue
                raise ErreurJira(self._message(e))
            except (urllib.error.URLError, TimeoutError, ConnectionError, EOFError) as e:
                raison = getattr(e, "reason", e)
                if isinstance(raison, ssl.SSLCertVerificationError):
                    raise ErreurJira("Certificat du serveur Jira non reconnu. Renseignez la variable JIRA_CA avec "
                                     "le chemin du certificat racine de l'entreprise (voir README).")
                if essai < 2:
                    time.sleep(self._pause * 2 ** essai)
                    continue
                raise ErreurJira(f"Jira injoignable ({raison}). Vérifiez l'adresse et le VPN.")

    @staticmethod
    def _message(e):
        if e.code == 401:
            return "Accès refusé par Jira (401) : jeton invalide ou expiré."
        if e.code == 403:
            return "Accès refusé par Jira (403) : droits insuffisants ou CAPTCHA demandé, à lever dans le navigateur."
        try:
            detail = " ".join(json.loads(e.read()).get("errorMessages", []))
        except Exception:
            detail = ""
        return f"Erreur Jira {e.code}. {detail}".strip()

    # --- Lectures ------------------------------------------------------------

    def moi(self):
        """Compte connecté : nom affiché et identifiants possibles dans les historiques."""
        m = self.get("myself")
        ids = {m[k] for k in ("key", "name") if m.get(k)}
        if not ids:
            raise ErreurJira("Jira n'a pas indiqué l'identifiant du compte connecté.")
        return {"nom": m.get("displayName") or m.get("name") or m["key"], "ids": ids}

    def login(self, cle):
        """Identifiant de connexion d'un compte, attendu par les recherches ; vide si Jira ne le donne pas."""
        try:
            return self.get("user", key=cle).get("name") or ""
        except ErreurJira:
            return ""

    def administre(self, cle):
        """Vrai si le compte connecté a la permission « Administrer les projets » sur ce projet."""
        droits = self.get("mypermissions", projectKey=cle).get("permissions", {})
        # PROJECT_ADMIN : ancien nom de la même permission.
        return any(droits.get(k, {}).get("havePermission") is True for k in ("ADMINISTER_PROJECTS", "PROJECT_ADMIN"))

    def projet(self, cle):
        try:
            return self.get("project/" + urllib.parse.quote(cle, safe=""))["name"]
        except ErreurJira as e:
            raise ErreurJira(f"Projet {cle} inaccessible. {e}")

    def champs(self):
        """Identifiants des champs propres à l'instance, découverts et non supposés."""
        if self._champs is None:
            tous = self.get("field")

            def par_type(suffixe):
                return next((c["id"] for c in tous
                             if (c.get("schema") or {}).get("custom", "").endswith(suffixe)), None)

            def par_nom(*noms):
                return next((c["id"] for n in noms for c in tous if normaliser(c.get("name")) == n), None)

            self._champs = {
                "epic": par_type(":gh-epic-link") or par_nom("epic link", "lien d epopee", "lien epic"),
                "sprint": par_type(":gh-sprint") or par_nom("sprint"),
                "version": par_nom("version souhaitee", "versions souhaitees", "version s souhaitee s"),
            }
        return self._champs

    def chercher(self, jql, champs, historique=False, progres=None, lot=50):
        """Tous les résultats, paginés. Renvoie (tickets, complet)."""
        params = {"jql": jql, "fields": ",".join(champs), "maxResults": lot, "validateQuery": "false"}
        if historique:
            params["expand"] = "changelog"
        page = self.get("search", startAt=0, **params)
        recus, total = page.get("issues", []), page.get("total", 0)
        tickets, taille = {t["key"]: t for t in recus}, len(recus)

        def tranche(depart):
            """Une page ; Jira peut la servir en plusieurs fois."""
            res, fin = [], min(depart + taille, total)
            while depart < fin:
                lus = self.get("search", startAt=depart, **{**params, "maxResults": fin - depart}).get("issues", [])
                if not lus:
                    break
                res += lus
                depart += len(lus)
            return res

        if progres:
            progres(min(taille, total), total)
        with ThreadPoolExecutor(SIMULTANEES) as fils:
            nombre = taille
            for lus in fils.map(tranche, range(taille, total, taille) if taille else ()):
                tickets.update((t["key"], t) for t in lus)
                nombre += len(lus)
                if progres:
                    progres(min(nombre, total), total)
            if historique:
                def completer(cle):
                    return self.get("issue/" + cle, expand="changelog", fields="summary").get("changelog")
                tronques = [c for c, t in tickets.items() if _tronque(t)]
                for cle, journal in zip(tronques, fils.map(completer, tronques)):
                    tickets[cle]["changelog"] = journal
        return list(tickets.values()), len(tickets) >= total

    def par_cles(self, projet, cles, champs):
        cles, res = sorted(cles), {}
        for i in range(0, len(cles), 50):
            lot = ",".join(f'"{c}"' for c in cles[i:i + 50])
            trouves, _ = self.chercher(f'project = "{projet}" AND key in ({lot})', champs)
            res.update((t["key"], t) for t in trouves)
        return res


def _tronque(ticket):
    j = ticket.get("changelog")
    return not j or j.get("total", 0) > len(j.get("histories", []))


historique_tronque = _tronque


def noms_sprints(valeur):
    res = []
    for s in valeur if isinstance(valeur, list) else [valeur] if valeur else []:
        if isinstance(s, dict):
            nom = s.get("name")
        else:  # Data Center : « ...Sprint@1a2b[id=1,...,name=Sprint 37,startDate=... »
            m = re.search(r"[\[,]name=(.*?)(?=,[A-Za-z]+=|\]$)", str(s))
            nom = m and m.group(1)
        if nom and nom not in res:
            res.append(nom)
    return res


def texte_champ(valeur):
    if isinstance(valeur, list):
        return ", ".join(filter(None, map(texte_champ, valeur)))
    if isinstance(valeur, dict):
        return str(valeur.get("name") or valeur.get("value") or "")
    return str(valeur or "")
