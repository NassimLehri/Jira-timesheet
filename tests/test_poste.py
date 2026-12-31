"""L'application telle qu'elle tourne sur le poste : lancement réel, mémoire entre deux lancements, services de Windows."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

ICI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ICI))

import app
import demo
from timesheet import coffre, sharepoint
from timesheet.conges import ErreurConges

WINDOWS = sys.platform == "win32"
ECRIRE = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import app
app.CONFIG, app.ANCIENNE_CONFIG = Path(sys.argv[2]) / "profil" / "config.json", Path(sys.argv[2]) / "rien"
a = app.Application()
for n in range(40):
    a._completer("droits", {sys.argv[3] + str(n): {"admin": True}})
"""


class Lancement:
    """Application démarrée comme par la personne, avec un profil vide propre au test."""

    def __init__(self, profil):
        env = {**os.environ, "APPDATA": str(profil), "HOME": str(profil), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        debut = ["cmd", "/c", str(ICI / "lancer.bat")] if WINDOWS else [sys.executable, str(ICI / "app.py")]
        self.p = subprocess.Popen([*debut, "--sans-navigateur", "--port", "0"], env=env, cwd=str(profil),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.sortie, adresse = [], threading.Event()

        def lire():
            for ligne in self.p.stdout:
                self.sortie.append(ligne.decode("utf-8", "replace"))
                if "http://127.0.0.1" in self.sortie[-1]:
                    adresse.set()
            adresse.set()
        self.fil = threading.Thread(target=lire, daemon=True)
        self.fil.start()
        adresse.wait(40)
        m = re.search(r"http://127\.0\.0\.1:\d+", "".join(self.sortie))
        if not m:
            self.fermer()
            raise AssertionError("L'application n'a pas démarré : " + "".join(self.sortie))
        self.url = m[0]
        page = urllib.request.urlopen(self.url + "/", timeout=20).read().decode()
        self.cle = re.search(r"CLE = '([^']+)'", page)[1]

    def demander(self, action, **q):
        r = urllib.request.Request(f"{self.url}/api/{action}", json.dumps(q).encode(), {"X-Cle": self.cle})
        return json.loads(urllib.request.urlopen(r, timeout=30).read())

    def fermer(self):
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            self.p.kill()
        self.p.wait(20)
        self.fil.join(20)
        self.p.stdout.close()


class Poste(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dossier = Path(tmp.name)

    def lancer(self):
        a = Lancement(self.dossier)
        self.addCleanup(lambda: a.p.poll() is None and a.fermer())
        return a

    def test_deux_lancements(self):
        serveur, url = demo.servir(demo.jeu(app.maintenant().date()))
        self.addCleanup(serveur.server_close)
        self.addCleanup(serveur.shutdown)
        a = self.lancer()
        i = a.demander("initial")
        self.assertEqual((i["version"], i["url"], i["jeton_memorise"], i["peut_memoriser"]), (app.VERSION, "", False, WINDOWS))
        self.assertEqual(Path(i["racine"]).parts[-2:], ("Timesheet Jira", "Rapports"))
        r = a.demander("connexion", url=url, jeton=demo.JETON, memoriser=True)
        self.assertEqual((r["nom"], r["memorise"], r["alerte"]), ("Alice MARTIN", WINDOWS, ""))
        self.assertIn("epics", a.demander("semaine", projet="DEMO"))
        a.fermer()
        for f in self.dossier.rglob("*.*"):
            if f.is_file():
                self.assertNotIn(demo.JETON.encode(), f.read_bytes(), f.name)
        b = self.lancer()
        i = b.demander("initial")
        self.assertEqual((i["url"], i["projet"], i["jeton_memorise"], i["information"]), (url, "DEMO", WINDOWS, ""))
        if WINDOWS:  # jeton chiffré par Windows, relu au lancement suivant
            self.assertEqual(b.demander("connexion", url=url, jeton="")["nom"], "Alice MARTIN")

    def test_deux_fenetres_simultanees(self):
        ps = [subprocess.Popen([sys.executable, "-c", ECRIRE, str(ICI), str(self.dossier), x], stderr=subprocess.PIPE) for x in "ab"]
        for p in ps:
            _, erreurs = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, erreurs.decode("utf-8", "replace"))
        lu = json.loads((self.dossier / "profil" / "config.json").read_text("utf-8"))
        self.assertEqual(len(lu["droits"]), 80)


@unittest.skipUnless(WINDOWS, "services de Windows")
class Windows(unittest.TestCase):
    def test_jeton_chiffre_par_windows(self):
        c = coffre.chiffrer("jeton é", "https://jira.exemple.fr")
        self.assertNotIn("jeton", c)
        self.assertEqual(coffre.dechiffrer(c, "https://jira.exemple.fr"), "jeton é")
        with self.assertRaises(OSError):
            coffre.dechiffrer(c, "https://autre.exemple.fr")

    def test_dossiers_personnels(self):
        for d in (sharepoint.dossier_documents(), sharepoint.dossier_telechargements()):
            self.assertTrue(d.is_absolute() and "%" not in str(d), d)

    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS"), "poste sans Excel seulement")
    def test_script_excel_sans_excel(self):
        """PowerShell comprend le script et l'absence d'Excel est expliquée."""
        t = time.monotonic()
        with self.assertRaisesRegex(ErreurConges, "Excel n'a pas pu être démarré"):
            sharepoint.lire_par_excel("https://exemple.sharepoint.com/sites/a/Documents/g.xlsx", delai=90)
        self.assertLess(time.monotonic() - t, 90)


if __name__ == "__main__":
    unittest.main()
