"""Lancement : python -m unittest discover tests   (données entièrement fictives)"""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from html import unescape
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import demo
from timesheet import calcul, coffre, rapport, semaine, service, sharepoint
from timesheet.calendrier import duree, feries, lire_date_jira, lundis_du_mois, ouvre, temps_ouvre, titre_semaine
from timesheet.conges import Classeur, ErreurConges, Presences, onglets_periode
from timesheet.jira import ErreurJira, Jira, noms_sprints

L = date(2026, 12, 7)
DT = datetime


class Calendrier(unittest.TestCase):
    def test_feries(self):
        self.assertEqual({f"{d:%d/%m}" for d in feries(2026)},
                         {"01/01", "06/04", "01/05", "08/05", "14/05", "25/05", "14/07", "15/08", "01/11", "11/11", "25/12"})

    def test_heure_paris(self):
        self.assertEqual(lire_date_jira("2026-07-01T10:00:00.000+0000"), DT(2026, 7, 1, 12))
        self.assertEqual(lire_date_jira("2026-12-01T10:00:00.000+0100"), DT(2026, 12, 1, 10))
        self.assertEqual(lire_date_jira("2026-10-25T01:00:00Z"), DT(2026, 10, 25, 2))

    def test_semaine_a_cheval(self):
        self.assertEqual(lundis_du_mois(2026, 12)[-1], date(2026, 12, 28))
        self.assertEqual(lundis_du_mois(2027, 1)[0], date(2027, 1, 4))
        self.assertEqual(titre_semaine(date(2026, 12, 28), DT(2027, 1, 4)),
                         "Semaine du 28 décembre 2026 au 3 janvier 2027 — arrêtée au 3 janvier à 23:59")

    def test_noel_exclu(self):
        self.assertFalse(ouvre(date(2026, 12, 25)))
        self.assertEqual(temps_ouvre([(DT(2026, 12, 21), DT(2026, 12, 28))]), (32 * 3600,) * 2)

    def test_demi_journee(self):
        p = {L: "demi"}
        self.assertEqual(duree(*temps_ouvre([(DT(2026, 12, 7), DT(2026, 12, 8))], p)), "4 h")
        self.assertEqual(duree(*temps_ouvre([(DT(2026, 12, 7, 9), DT(2026, 12, 7, 15))], p)), "entre 2 h et 4 h")


class Conges(unittest.TestCase):
    jours = [L + timedelta(i) for i in range(5)]

    def lire(self, lignes, **k):
        return Presences(Classeur(demo.classeur(lignes), "x.xlsx"), ["Presences"], **k)

    def test_grille_et_transposee(self):
        lignes = demo.grille_demo(L)[1:]
        n = max(map(len, lignes))
        for g in (lignes, [[l[i] if i < len(l) else "" for l in lignes] for i in range(n)]):
            p = self.lire(g)
            self.assertEqual(p.etats("Alice Martin", self.jours), ({date(2026, 12, 9): "absent"}, []))
            self.assertEqual(p.etats("Bruno PETIT", self.jours)[0], {date(2026, 12, 10): "demi"})
            self.assertIn("absent(e) de la grille", p.etats("Chloé DURAND", self.jours)[1][0])

    def test_rien_n_est_invente(self):
        p = self.lire([["Nom", *self.jours], ["Zoé", 1, "RTT", "", "a", 1]])
        etats, notes = p.etats("Zoé", self.jours)
        self.assertEqual(etats, {date(2026, 12, 10): "absent"})
        self.assertEqual(len(notes), 2)

    def test_homonymes_et_correspondance(self):
        p = self.lire([["Nom", *self.jours], ["Zoé", "C", 1, 1, 1, 1], ["Zoé", 1, 1, 1, 1, 1]])
        self.assertEqual(p.etats("Zoé", self.jours)[0], {})
        p = self.lire([["Nom", *self.jours], ["Z. Roy", "C", 1, 1, 1, 1]], correspondances={"Zoé ROY": "Z. Roy"})
        self.assertEqual(p.etats("Zoé Roy", self.jours)[0], {L: "absent"})

    def test_grille_avec_equipe_et_totaux(self):
        jours = [date(2026, 12, 1) + timedelta(i) for i in range(31)]
        un = [1] * 31
        p = self.lire([["", "", "", *[date(2026, m, 1) for m in range(1, 13)]],
                       ["Projet", "", "", *jours],
                       ["Equipe A", "DEV", "Alice MARTIN", *["C" if d == L else 1 for d in jours]],
                       ["Equipe A", "PO", "Bruno", *un], ["Equipe A", "DEV", "D. ROY", *un], ["Equipe A", "DEV", "E. ROY", *un],
                       ["TOTAL", "", "", *[12] * 31]])
        a = p.apercu(["Alice MARTIN", "Bruno PETIT", "Zoé ROY"])
        self.assertEqual((a["du"], a["au"]), ("01/12/2026", "31/12/2026"))
        self.assertNotIn("TOTAL", a["lignes"])
        self.assertEqual([(x["trouve"], x["propose"]) for x in a["personnes"]],
                         [(True, ""), (False, "Bruno"), (False, "")])
        p.correspondances = {"bruno petit": "Equipe A PO Bruno"}
        self.assertEqual(p.etats("Bruno PETIT", self.jours), ({}, []))
        self.assertEqual(p.etats("Alice MARTIN", self.jours)[0], {L: "absent"})

    def test_noms_sans_equipe_ni_role(self):
        def ligne(role, nom, absent=None):
            return ["Equipe A", role, nom, *["C" if d == absent else 1 for d in self.jours]]
        lignes = [["", "", "", *self.jours], ligne("PIL", "Zoé Roy", L), ligne("PO", "Bruno Petit"), ligne("QA", "S. Salim", self.jours[1]),
                  ligne("DEV", "Chloé Durand"), ligne("DEV", "Marc Blanc")]
        tous = ["Bruno Petit", "Chloé Durand", "Marc Blanc", "S. Salim", "Zoé Roy"]
        self.assertEqual(self.lire(lignes).apercu()["lignes"], tous)
        a = self.lire(lignes).apercu(["Bruno PETIT"])
        self.assertEqual((a["lignes"], a["libres"]), (tous, ["Chloé Durand", "Marc Blanc", "S. Salim", "Zoé Roy"]))
        # Le compte connecté n'a pas de ticket : sa ligne n'est pas attribuable à une autre personne pour autant.
        p = self.lire(lignes, correspondances={"Salma SALIM": "Equipe A PIL Zoé Roy"})
        a = p.apercu(["Bruno PETIT", "Salma SALIM"], ["Zoé ROY"])
        self.assertNotIn("Zoé Roy", a["libres"])
        self.assertEqual((a["personnes"][1]["trouve"], a["personnes"][1]["conflit"]), (False, "Zoé ROY"))
        p = self.lire(lignes, correspondances={"Salma SALIM": "Equipe A QA S. Salim"})  # ancien choix, avec le rôle
        self.assertEqual(p.apercu(["Salma SALIM"])["personnes"][0]["choix"], "S. Salim")
        p = self.lire(lignes, correspondances={"Salma SALIM": "S. Salim"})
        self.assertEqual(p.etats("Salma SALIM", self.jours), ({self.jours[1]: "absent"}, []))
        deux = [["", "", "", *self.jours]] + [["PO", n, m, *[1] * 5] for n, m in (("Roy", "Zoé"), ("Petit", "Bruno"), ("Blanc", "Marc"))]
        self.assertEqual(self.lire(deux).apercu(["Zoé ROY"])["libres"], ["Blanc Marc", "Petit Bruno"])
        self.assertEqual(self.lire(deux).apercu()["lignes"], ["Blanc Marc", "Petit Bruno", "Roy Zoé"])

    def test_colonne_des_noms(self):
        lignes = [["", "", "", "", *self.jours], ["Equipe A", "PIL", "Zoé Roy", "x", "C", 1, 1, 1, 1], ["Equipe A", "PO", "Bruno Petit", "x", *[1] * 5],
                  ["TOTAL", "", "", "", *[1] * 5]]

        def lire(colonne, **k):
            return Presences(Classeur(demo.classeur(lignes), "g.xlsx"), ["Presences"], colonne=colonne, **k)
        p = lire("c")
        self.assertEqual(p.apercu()["lignes"], ["Bruno Petit", "Zoé Roy"])
        self.assertEqual(p.etats("Zoé ROY", self.jours), ({L: "absent"}, []))
        self.assertEqual(lire("C", correspondances={"Z. R.": "Equipe A PIL Zoé Roy"}).etats("Z. R.", self.jours)[0], {})
        # Lignes au-dessus de la première personne : ignorées, mais leurs dates servent.
        lignes[1:1] = [["", "", "Titre de démonstration", "", *[1] * 5]]
        self.assertEqual(lire("C").apercu()["lignes"], ["Bruno Petit", "Titre de démonstration", "Zoé Roy"])
        self.assertEqual(lire("C", ligne="3").apercu()["lignes"], ["Bruno Petit", "Zoé Roy"])
        self.assertEqual(lire("C", ligne="4").apercu()["lignes"], ["Bruno Petit"])
        for mauvaise in ("80", "x"):
            with self.assertRaisesRegex(ErreurConges, "ligne"):
                lire("C", ligne=mauvaise)
        for mauvaise in ("Z", "3"):
            with self.assertRaisesRegex(ErreurConges, "[Cc]olonne"):
                lire(mauvaise)

    def test_onglets_periode(self):
        noms = ["Synthese", "Equipe A 2025", "Equipe A 2026", "Equipe A 2027", "CAF 2026"]

        def choix(annee, mois, prefixe="Equipe A", noms=noms):
            r = onglets_periode(noms, annee, mois, prefixe)
            return r["onglets"], r["manquants"]
        self.assertEqual(choix(2026, 6), (["Equipe A 2026"], []))
        self.assertEqual(choix(2026, 1), (["Equipe A 2026", "Equipe A 2025"], []))
        self.assertEqual(choix(2026, 12), (["Equipe A 2026", "Equipe A 2027"], []))
        self.assertEqual(choix(2027, 12), (["Equipe A 2027"], ["Equipe A 2028"]))
        self.assertEqual(choix(2026, 6, ""), ([], []))  # deux familles : on ne devine pas
        self.assertEqual(choix(2026, 6, "", noms[:3]), (["Equipe A 2026"], []))
        self.assertEqual(choix(2026, 6, noms=["Grille equipe a 2026 v2"]), (["Grille equipe a 2026 v2"], []))
        self.assertEqual(choix(2026, 6, noms=["Equipe A 2026 v1", "Equipe A 2026 v2"]), ([], ["Equipe A 2026"]))

    def test_deux_annees(self):
        """Chaque année vient de son onglet ; un onglet sans dates est ignoré et signalé."""
        c = Classeur(demo.classeur([["x"]]), "g.xlsx")
        jours = [date(2026, 12, 28) + timedelta(i) for i in range(8)]
        feuilles = {"E 2026": [["Nom", *jours], ["Zoé", *["C"] * 8]], "E 2027": [["Nom", "", *jours], ["Zoé", "Dev", *[1] * 8]],
                    "E 2028": [["vide"]]}

        def cellules(o):
            return {(i, j): float((v - date(1899, 12, 30)).days) if isinstance(v, date) else float(v) if v == 1 else v
                    for i, l in enumerate(feuilles[o]) for j, v in enumerate(l) if v != ""}
        c.cellules = cellules
        p = Presences(c, list(feuilles))
        self.assertEqual(p.ignores, ["E 2028"])
        etats, notes = p.etats("Zoé", [date(2026, 12, 31), date(2027, 1, 4)])
        self.assertEqual((etats, notes), ({date(2026, 12, 31): "absent"}, []))

    def test_numeros_de_jour(self):
        p = self.lire([["", "novembre 2026", "", "", "décembre 2026", "", "", ""], ["Nom", 28, 29, 30, 1, 2, 3, 4],
                       ["Zoé", "", "", 1, "C", 1, 1, 1]])
        self.assertEqual(p.etats("Zoé", [date(2026, 11, 30), date(2026, 12, 1)]), ({date(2026, 12, 1): "absent"}, []))

    def test_formes_d_en_tete(self):
        """Mois, semaines, initiales puis numéros de jour, année entière, colonnes de totaux."""
        jours = [date(2026, 1, 1) + timedelta(i) for i in range(365)]
        ini = ["lun", "mar", "mer", "jeu", "ven", "sam", "dim"]
        absent = date(2026, 12, 15)
        noms = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
        mois = [noms[d.month - 1] if d.day == 1 else "" for d in jours]
        fusion = [date(d.year, d.month, 1) for d in jours]
        semaine, sprints = [ini[d.weekday()] for d in jours], [d - timedelta(d.weekday()) for d in jours]
        codes = ["C" if d == absent else 1 for d in jours]
        for entetes in ([mois, semaine, [d.day for d in jours]], [fusion, semaine, [d.day for d in jours]],
                        [fusion, sprints[:0] + [f"S{d.isocalendar()[1]}" for d in jours], [i[0].upper() for i in semaine], [str(d.day) for d in jours]],
                        [mois, [f"{ini[d.weekday()]}. {d.day}" for d in jours]], [[f"{d:%d/%m}" for d in jours]],
                        [[f"{d.day}-{noms[d.month - 1][:4]}." for d in jours if True]], [[f"{d:%d/%m/%y}" for d in jours]],
                        [semaine, jours]):
            lignes = [["", "", *e, "", 22, 18] for e in entetes] + [["DEV", "Zoé ROY", *codes, "", 200, 3]]
            c = Classeur(demo.classeur(lignes, "Equipe 2026"), "g.xlsx")
            p = Presences(c, ["Equipe 2026"])
            self.assertEqual(p.etats("Zoé ROY", jours), ({absent: "absent"}, []), entetes[-1][:3])

    def test_mois_mal_places(self):
        """Douze mois côte à côte au-dessus de 31 jours : rien ne dit de quel mois il s'agit."""
        lignes = [["", *[date(2026, m, 1) for m in range(1, 13)]], ["Nom", *range(1, 32)], ["Zoé ROY", *[1] * 31]]
        with self.assertRaises(ErreurConges) as e:
            self.lire(lignes)
        self.assertIn("ligne 2, 32 cellules : texte, 1, 2", str(e.exception))
        self.assertNotIn("Zoé", str(e.exception))

    def test_illisible(self):
        with self.assertRaises(ErreurConges):
            Classeur(b"pas un classeur", "x.xlsx")
        with self.assertRaises(ErreurConges):
            self.lire([["Nom", "lundi"], ["Zoé", 1]])


class SharePoint(unittest.TestCase):
    G = "3FCD3CDA-0000-4DC7-953A-F4F4D37218FB"
    DOC = ("https://exemple.sharepoint.com/sites/EQUIPE/_layouts/15/Doc.aspx?sourcedoc=%7B" + G +
           "%7D&file=Cong%C3%A9s-demo.xlsm&action=default&mobileredirect=true")

    def test_liens(self):
        self.assertTrue(sharepoint.Lien(self.DOC).candidats[0].endswith("/Documents partages/Congés-demo.xlsm"))
        self.assertEqual(sharepoint.Lien(self.DOC, "Shared Documents/X").candidats[0].split("EQUIPE/")[1], "Shared Documents/X/Congés-demo.xlsm")
        with self.assertRaises(ErreurConges):
            sharepoint.Lien(self.DOC, "a|b")
        l = sharepoint.Lien(self.DOC, "/Dossier/")
        self.assertEqual(l.nom, "Congés-demo.xlsm")
        self.assertEqual(l.candidats[0], "https://exemple.sharepoint.com/sites/EQUIPE/Documents partages/Dossier/Congés-demo.xlsm")
        self.assertEqual(l.telechargement, "https://exemple.sharepoint.com/sites/EQUIPE/_layouts/15/download.aspx?UniqueId=" + self.G)
        l = sharepoint.Lien("https://exemple.sharepoint.com/:x:/r/sites/E/Docs%20A/f.xlsx?d=w1&web=1")
        self.assertEqual(l.candidats, ["https://exemple.sharepoint.com/sites/E/Docs A/f.xlsx"])
        for mauvais in ("http://exemple.sharepoint.com/a.xlsx", "https://sharepoint.com.pirate.fr/a.xlsx", "https://exemple.sharepoint.com/x"):
            with self.assertRaises(ErreurConges):
                sharepoint.Lien(mauvais)

    def test_excel(self):
        def faux(env, delai):
            Path(env["TS_COPIE"]).write_bytes(b"PKcontenu")
            return ["PID:1", "ECHEC:introuvable", "OK:" + env["TS_LIENS"].split("|")[1]]
        self.assertEqual(sharepoint.lire_par_excel(self.DOC, lancer=faux)[:2], (b"PKcontenu", "Congés-demo.xlsm"))
        with self.assertRaisesRegex(ErreurConges, "- https://a : refus\n- https://b : absent"):
            sharepoint.lire_par_excel(self.DOC, lancer=lambda e, d: ["ECHEC:https://a : refus", "ECHEC:https://b : absent"])

        def chiffre(env, delai):
            Path(env["TS_COPIE"]).write_bytes(b"\xd0\xcf\x11\xe0")
            return ["OK:x"]
        with self.assertRaisesRegex(ErreurConges, "chiffrée"):
            sharepoint.lire_par_excel(self.DOC, lancer=chiffre)

    def test_navigateur(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "Congés-demo.xlsm").write_bytes(b"ancien")

            def ouvrir(url):
                (Path(t) / "autre.xlsx").write_bytes(b"x")
                (Path(t) / "Congés-demo (1).xlsm").write_bytes(b"nouveau")
            r = sharepoint.lire_par_navigateur(self.DOC, 5, t, ouvrir, 0.02)
            self.assertEqual(r[:2], (b"nouveau", "Congés-demo.xlsm"))
            with self.assertRaises(ErreurConges):
                sharepoint.lire_par_navigateur(self.DOC, 0.1, t, lambda u: None, 0.02)


class Selection(unittest.TestCase):
    def lire(self, **k):
        return calcul.lire_ticket(demo.ticket("DEMO-9", "t", DT(2026, 10, 1), **k), {"epic": None, "sprint": None}, {})

    CATS = {"1": "new", "2": "indeterminate", "3": "indeterminate", "4": "done", "8": "done", "9": "done"}

    def test_reconstitution(self):
        """Le journal décide : un commentaire, avant ou après la semaine, ne change pas le résultat."""
        ref = DT(2026, 12, 14)

        def retenir(cats=self.CATS, **k):
            retenus, dormants = calcul.selectionner([self.lire(qui="a", **k)], DT(2026, 12, 7), ref, cats)
            return len(retenus), len(dormants)
        encours = [(DT(2026, 10, 5), "status", "In Progress")]
        for maj in (None, DT(2026, 12, 10), DT(2026, 12, 20)):
            self.assertEqual(retenir(maj=maj), (0, 0))  # à faire, sans changement
            self.assertEqual(retenir(maj=maj, evenements=encours), (1, 1))
            self.assertEqual(retenir(maj=maj, evenements=encours, cats={}), (0, 0))
        self.assertEqual(retenir(evenements=[(DT(2026, 12, 10), "status", "In Progress")]), (1, 0))
        self.assertEqual(retenir(evenements=[(DT(2026, 12, 1), "assignee", "b")]), (1, 0))
        # Commencé après la semaine : il n'y était pas en cours.
        self.assertEqual(retenir(evenements=[(DT(2026, 12, 15), "status", "In Progress")]), (0, 0))

    def test_fin_de_vie_par_categorie(self):
        with mock.patch.dict(demo.STATUTS, {"Résolu": "8", "Approuvé": "9"}):
            def heures(statut, jour, cats=self.CATS):
                t = self.lire(qui="a", evenements=[(DT(2026, 12, 2), "status", "In Progress"), (jour, "status", statut)])
                lignes, _ = calcul.calculer_semaine([t], L, DT(2026, 12, 14), calcul.Exclusions(""), cats=cats)
                return [l.mini / 3600 for l in lignes]
            mardi, avant, ancien = DT(2026, 12, 8, 9), DT(2026, 12, 3), DT(2026, 11, 20)
            self.assertEqual((heures("Résolu", mardi), heures("Résolu", avant)), ([8], []))
            self.assertEqual(heures("Résolu", avant, {}), [40])  # catégories inconnues : noms seulement
            self.assertEqual((heures("Done", mardi, {}), heures("Done", mardi)), ([8], [8]))
            # Approuvé termine le ticket, quelle que soit sa catégorie dans Jira.
            for cats in (self.CATS, {}, {**self.CATS, "9": "indeterminate"}):
                self.assertEqual((heures("Approuvé", mardi, cats), heures("Approuvé", avant, cats)), ([8], []))
            t = self.lire(qui="a", evenements=[(ancien, "status", "Approuvé"), (mardi, "assignee", "b")])
            self.assertEqual(calcul.selectionner([t], DT(2026, 12, 7), DT(2026, 12, 14), self.CATS)[0], [])

    def test_journal_incoherent(self):
        b = demo.ticket("DEMO-9", "t", DT(2026, 12, 1), [(DT(2026, 12, 8, 10), "assignee", "b")], qui="a")
        b["fields"]["assignee"] = {"key": "c", "displayName": "Chloé DURAND"}
        t = calcul.lire_ticket(b, {"epic": None, "sprint": None}, {})
        lignes, _ = calcul.calculer_semaine([t], L, DT(2026, 12, 14), calcul.Exclusions(""))
        self.assertTrue(all("incohérent" in l.alertes[0] for l in lignes))

    def test_depart(self):
        t = self.lire(evenements=[(DT(2026, 12, 9), "status", "In Progress")], qui="a")
        lignes, _ = calcul.calculer_semaine([t], L, DT(2026, 12, 14), calcul.Exclusions("alice martin ; 2026-12-09"))
        self.assertEqual(lignes[0].mini, 16 * 3600)

    def test_sprints(self):
        self.assertEqual(noms_sprints(["x.Sprint@1[id=1,name=Sprint, bis 3,startDate=2026,sequence=1]", {"name": "S4"}]),
                         ["Sprint, bis 3", "S4"])


class Bout_en_bout(unittest.TestCase):
    def setUp(self):
        self.serveur, url = demo.servir(demo.jeu(L))
        self.addCleanup(self.serveur.server_close)
        self.addCleanup(self.serveur.shutdown)
        self.jira = Jira(url, demo.JETON, pause=0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.racine = Path(tmp.name)
        self.presences = Presences(Classeur(demo.classeur(demo.grille_demo(L)), "g.xlsx"), ["Presences"])

    def generer(self, maintenant, **k):
        k.setdefault("presences", self.presences)
        k.setdefault("exclusions", "compte_auto")
        self.d = service.Demande("DEMO", 2026, 12, self.racine, **k)
        return service.generer(self.d, self.jira, maintenant)

    def lignes(self, lundi=L):
        sh, *_ = rapport.relire(self.d.html.read_text("utf-8"), lundis_du_mois(2026, 12))
        return {(p, c): h for p, c, h in rapport.lignes_html(sh[lundi][0])}

    def test_durees(self):
        self.generer(DT(2026, 12, 14, 8))
        self.assertEqual(self.lignes(), {
            ("Alice MARTIN", "DEMO-10"): "18,5 h",   # jusqu'au jeudi 11:30, mercredi absent
            ("Alice MARTIN", "DEMO-11"): "16 h",     # cède le ticket mercredi 13:00, jour d'absence
            ("Bruno PETIT", "DEMO-11"): "16 h",      # 4 + demi-journée 4 + 8
            ("Bruno PETIT", "DEMO-12"): "entre 16 h et 17 h",  # rouvert le jeudi à 10:00, demi-journée indéterminée
            ("Chloé DURAND", "DEMO-13"): "35 h",
        })
        md = unescape(self.d.html.read_text("utf-8"))
        self.assertIn("Version souhaitée : Version 2.4", md)
        self.assertIn("Chloé DURAND : absent(e) de la grille", md)

    def test_portee(self):
        self.generer(DT(2026, 12, 14, 8))
        equipe, contenu = self.d.html, self.d.html.read_bytes()
        toutes = self.lignes()
        self.generer(DT(2026, 12, 14, 8), compte=self.jira.moi())
        self.assertEqual(self.d.html.name, "rapport-demo-decembre-2026-alice-martin.html")
        self.assertEqual(self.lignes(), {k: v for k, v in toutes.items() if k[0] == "Alice MARTIN"})
        self.assertNotIn("Bruno", self.d.html.read_text("utf-8"))
        self.assertNotIn("Chloé", self.d.html.read_text("utf-8"))
        self.assertEqual(equipe.read_bytes(), contenu)

    def test_portee_par_defaut(self):
        a = app.Application({"url": self.jira.url})
        a.connexion({"url": self.jira.url, "jeton": demo.JETON})
        q = {"projet": "DEMO", "mois": "12", "annee": "2026", "racine": str(self.racine)}
        self.assertEqual(a._demande(q).personne, "Alice MARTIN")
        self.assertEqual(a._personnes(q), ["Alice MARTIN"])
        self.assertEqual(a._demande({**q, "portee": "equipe"}).personne, "")
        self.assertEqual(len(a._personnes({**q, "portee": "equipe", "exclusions": "compte_auto"})), 3)
        self.assertTrue(a.droits(q)["admin"])
        self.serveur.RequestHandlerClass.admin = False
        self.assertFalse(a.droits({**q, "forcer": True})["admin"])
        q["portee"] = "equipe"
        for action in (a.semaines, a.generer, a._personnes):
            with self.assertRaisesRegex(ErreurJira, "réservé aux administrateurs"):
                action({**q, "sans_conges": True, "motif_sans_conges": "x"})
        self.assertFalse(any(self.racine.iterdir()))
        self.assertTrue(a.semaines({**q, "portee": "moi"})["semaines"])

    def test_cycle_de_vie(self):
        self.generer(DT(2026, 12, 9, 12))
        self.assertIn("arrêtée au 9 décembre à 12:00", unescape(self.d.html.read_text("utf-8")))
        r = self.generer(DT(2026, 12, 14, 12))
        self.assertIn("Semaine du 7 décembre : actualisée", r["semaines"])
        avant = self.d.html.read_text("utf-8")
        r = self.generer(DT(2026, 12, 21, 12))
        self.assertIn("Semaine du 7 décembre : conservée à l'identique", r["semaines"])
        lundis = lundis_du_mois(2026, 12)
        apres = self.d.html.read_text("utf-8")
        self.assertEqual(rapport.relire(avant, lundis)[0][L], rapport.relire(apres, lundis)[0][L])
        self.generer(DT(2026, 12, 21, 13), corrections={"2026-12-07": ""})
        md = unescape(self.d.html.read_text("utf-8"))
        self.assertIn("recalculée à la demande ; remplace la version arrêtée au 13 décembre à 23:59.", md)
        self.assertNotIn("Motif :", md)
        self.generer(DT(2026, 12, 21, 13), corrections={"2026-12-07": "congé oublié"})
        self.assertIn("Motif : congé oublié", unescape(self.d.html.read_text("utf-8")))

    def test_fichier_incoherent_preserve(self):
        self.generer(DT(2026, 12, 14, 8))
        self.d.html.write_text(self.d.html.read_text("utf-8").replace('<section class="week">', "<section>"), "utf-8")
        contenu = self.d.html.read_bytes()
        with self.assertRaises(service.ErreurRapport):
            self.generer(DT(2026, 12, 15, 8))
        self.assertEqual(self.d.html.read_bytes(), contenu)

    def test_ma_semaine(self):
        a = app.Application({"url": self.jira.url})
        a.connexion({"url": self.jira.url, "jeton": demo.JETON})
        q = {"projet": "demo", "lundi": "2026-12-09", "legende": {"present": "1", "absent": "C a", "demi": "0,5"}}
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 14, 8)):
            r = a.semaine(q)
            self.assertEqual((r["lundi"], r["conges"], [e["nom"] for e in r["epics"]]), ("2026-12-07", False, ["Refonte du parcours d'inscription"]))
            t = {x["cle"]: x for x in r["epics"][0]["tickets"]}
            # DEMO-10 : en cours lundi 10:00, clos jeudi 11:30. DEMO-11 : en cours mardi 09:30, cédé mercredi 13:00.
            self.assertEqual({k: (x["encours"], x["attribue"]) for k, x in t.items()}, {"DEMO-10": ("25,5 h", "26,5 h"), "DEMO-11": ("11,5 h", "20 h")})
            self.assertEqual((r["epics"][0]["encours"], r["epics"][0]["attribue"]), ("25,5 h", "26,5 h"))  # périodes réunies
            self.assertEqual([(b["jour"], b["de"], b["a"], b["actif"]) for b in t["DEMO-10"]["blocs"]][:2], [(0, 0, 0.125, False), (0, 0.125, 1, True)])
            a.classeur = Classeur(demo.classeur(demo.grille_demo(L), "Equipe 2026"), "g.xlsx")
            r = a.semaine(q)
            self.assertEqual((r["jours"][2]["etat"], r["epics"][0]["attribue"]), ("absent", "18,5 h"))
            self.assertFalse([b for t in r["epics"][0]["tickets"] for b in t["blocs"] if b["jour"] == 2])
            # Mêmes durées que le rapport.
            self.generer(DT(2026, 12, 14, 8), compte=self.jira.moi())
            self.assertEqual({k[1]: v for k, v in self.lignes().items()}, {t["cle"]: t["attribue"] for t in r["epics"][0]["tickets"]})
            with mock.patch.object(self.jira.__class__, "chercher", lambda *a, **k: ([], True)), self.assertRaisesRegex(ErreurJira, "FAUX inaccessible"):
                a.semaine({**q, "projet": "FAUX"})
            with self.assertRaisesRegex(ValueError, "pas encore commencé"):
                a.semaine({**q, "lundi": "2026-12-21"})
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 8, 11)):
            r = a.semaine({**q, "lundi": "", "forcer": True})
            self.assertEqual([j["etat"] for j in r["jours"]], ["", "", "absent", "futur", "futur"])
            self.assertEqual(max(b["a"] for t in r["epics"][0]["tickets"] for b in t["blocs"] if b["jour"] == 1), 0.25)

    def test_semaine_des_autres(self):
        a = app.Application({"url": self.jira.url})
        a.connexion({"url": self.jira.url, "jeton": demo.JETON})
        a.classeur = Classeur(demo.classeur(demo.grille_demo(L), "Equipe 2026"), "g.xlsx")
        q = {"projet": "DEMO", "lundi": "2026-12-07", "exclusions": "compte_auto", "legende": {"present": "1", "absent": "C a", "demi": "0,5"}}
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 14, 8)):
            self.assertEqual([(p["nom"], p["moi"], p["exclu"], p["depart"]) for p in a.equipe({**q, "exclusions": "compte_auto\nbruno petit ; 2026-12-09"})["personnes"]],
                             [("Alice MARTIN", True, False, ""), ("Bruno PETIT", False, False, "09/12/2026"),
                              ("Chloé DURAND", False, False, ""), ("compte_auto", False, True, "")])
            # Les noms sont mémorisés : une panne de Jira ne vide pas la liste, un autre compte ne la reçoit pas.
            self.assertEqual(a.config["equipes"]["DEMO"], {"b": "Bruno PETIT", "c": "Chloé DURAND", "svc": "compte_auto"})
            with mock.patch.object(self.jira.__class__, "chercher", side_effect=ErreurJira("panne")):
                r = a.equipe(q)
                self.assertEqual((len(r["personnes"]), r["souci"]), (4, "panne"))
            moi = a.semaine(q)
            self.assertEqual((moi["autre"], [k for k in a.lus if k != "source"]), ("", [""]))
            r = a.semaine({**q, "personne": "b"})
            self.assertEqual((r["autre"], a.lus["b"]["jql"]), ("Bruno PETIT", '"bruno petit"'))  # sans lire tout le projet
            self.assertEqual({k: v for k, v in a.semaine(q).items() if k != "lu"}, {k: v for k, v in moi.items() if k != "lu"})
            self.generer(DT(2026, 12, 14, 8))
            for i, nom in (("b", "Bruno PETIT"), ("c", "Chloé DURAND")):
                r = a.semaine({**q, "personne": i})
                self.assertTrue(r["epics"][0]["blocs"])
                self.assertEqual({k[1]: v for k, v in self.lignes().items() if k[0] == nom},
                                 {t["cle"]: t["attribue"] for e in r["epics"] for t in e["tickets"]})
                # Exclue du rapport, la personne reste consultable.
                self.assertEqual(a.semaine({**q, "personne": i, "exclusions": nom})["epics"], r["epics"])
            with self.assertRaisesRegex(ValueError, "aucun ticket récent"):
                a.semaine({**q, "personne": "inconnu"})
            self.serveur.RequestHandlerClass.admin = False
            self.addCleanup(setattr, self.serveur.RequestHandlerClass, "admin", True)
            a.droits({"projet": "DEMO", "forcer": True})
            for essai in (lambda: a.semaine({**q, "personne": "b"}), lambda: a.equipe(q)):
                with self.assertRaisesRegex(ErreurJira, "réservée aux administrateurs"):
                    essai()
            # Même en se disant administrateur dans la demande, on n'obtient que sa propre semaine.
            for ruse in ({"portee": "equipe"}, {"admin": True}, {"personne": "a"}):
                self.assertEqual(a.semaine({**q, **ruse})["epics"], moi["epics"])

    def test_ticket_en_cours_non_modifie(self):
        """En cours depuis deux mois sans modification : compté chaque semaine, dans la vue comme dans le rapport."""
        cree = DT(2026, 10, 1, 9)
        self.serveur.RequestHandlerClass.tickets = [
            demo.ticket("DEMO-20", "En cours", cree, [(DT(2026, 10, 5, 9), "status", "In Progress")], qui="a"),
            demo.ticket("DEMO-21", "Jamais commencé", cree, qui="a"),
            demo.ticket("DEMO-22", "Fait en octobre", cree, [(DT(2026, 10, 6, 9), "status", "In Progress"), (DT(2026, 10, 9, 9), "status", "Done"),
                                                             (DT(2026, 10, 9, 9), "resolution", "Fixed")], qui="a")]
        a = app.Application({"url": self.jira.url})
        a.connexion({"url": self.jira.url, "jeton": demo.JETON})

        def lire(lundi):
            r = a.semaine({"projet": "DEMO", "lundi": lundi, "mois": "12", "annee": "2026"})
            return {t["cle"]: (t["encours"], bool(t["alertes"])) for e in r["epics"] for t in e["tickets"]}
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 14, 8)):
            self.assertEqual(lire("2026-12-07"), {"DEMO-20": ("40 h", True)})
            self.assertEqual(lire("2026-11-16"), {"DEMO-20": ("40 h", True)})
            self.assertEqual(lire("2026-10-05"), {"DEMO-20": ("40 h", False), "DEMO-21": ("0 h", False), "DEMO-22": ("24 h", False)})
        self.generer(DT(2026, 12, 14, 8), compte=self.jira.moi())
        self.assertEqual(self.lignes(), {("Alice MARTIN", "DEMO-20"): "32 h"})  # absente le mercredi dans le fichier de congés
        texte = unescape(self.d.html.read_text("utf-8"))
        self.assertIn(calcul.DORMANT, texte)
        self.assertIn("Depuis la version 32", texte)
        self.assertNotIn("Recherche par catégorie", texte)
        # Jira qui refuse la recherche ou ne donne pas les catégories : le rapport se fait et le signale.
        vrai = Jira.chercher

        def refuser(client, jql, *a, **k):
            if "statusCategory" in jql:
                raise ErreurJira("Erreur Jira 400.")
            return vrai(client, jql, *a, **k)
        for panne, message in ((mock.patch.object(Jira, "chercher", refuser), "Recherche par catégorie de statut refusée"),
                               (mock.patch.object(semaine, "categories", lambda c: {}), "Catégories de statut non fournies")):
            with panne:
                res = self.generer(DT(2026, 12, 14, 8), compte=self.jira.moi(), corrections={"2026-12-07": ""})
            self.assertTrue([l for l in res["limites"] if message in l])
            self.assertEqual(self.lignes(), {})

    def test_ancien_assigne_propose(self):
        """Une personne dont le seul ticket a été réattribué depuis figure dans la liste, comme dans le rapport."""
        def j(jour, h=9):
            return DT(2026, 12, jour, h)
        q = {"projet": "DEMO", "lundi": "2026-12-07"}
        vrai, demandes = Jira.chercher, []
        noms = mock.patch.dict(demo.PERSONNES, {"z": "Zoé ROUX", "v": "Victor VIEUX"})
        noms.start()
        self.addCleanup(noms.stop)
        self.serveur.RequestHandlerClass.tickets = [
            demo.ticket("DEMO-30", "Repris", j(7), [(j(7, 10), "assignee", "z"), (j(15), "assignee", "b")]),
            demo.ticket("DEMO-31", "Ancien", j(1), [(j(2), "assignee", "a")], qui="v")]

        def ouvrir():
            a = app.Application({"url": self.jira.url})
            a.connexion({"url": self.jira.url, "jeton": demo.JETON})
            return a

        def noter(client, jql, *args, **k):
            demandes.append(jql)
            if "CHANGED" in jql and refuser:
                raise ErreurJira(f"Erreur Jira {refuser}.")
            return vrai(client, jql, *args, **k)
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 21, 8)), mock.patch.object(Jira, "chercher", noter):
            for refuser, noms, souci in (("", ["Alice MARTIN", "Bruno PETIT", "Zoé ROUX"], ""), ("400", ["Alice MARTIN", "Bruno PETIT", "Zoé ROUX"], ""),
                                         ("503", ["Alice MARTIN", "Bruno PETIT"], "Erreur Jira 503.")):
                a = ouvrir()
                r = a.equipe(q)
                self.assertEqual(([p["nom"] for p in r["personnes"]], r["souci"]), (noms, souci))
            self.assertTrue([d for d in demandes if 'assignee CHANGED AFTER "2026-12-06 00:00"' in d])
            refuser = ""
            a = ouvrir()
            a.equipe(q)
            r = a.semaine({**q, "personne": "z"})
            self.assertEqual([t["cle"] for e in r["epics"] for t in e["tickets"]], ["DEMO-30"])
            self.assertEqual((a.lus["z"]["jql"], a.config["identifiants"]["z"]), ('"zoé roux"', "zoé roux"))  # sans lire tout le projet
            # Identifiant refusé par Jira : lecture de tout le projet, même résultat.
            b = ouvrir()
            b.equipe(q)
            with mock.patch.object(Jira, "login", lambda *a: ""):
                self.assertEqual(b.semaine({**q, "personne": "z"})["epics"], r["epics"])
            self.assertIn("*", b.lus)
            # Le rapport d'équipe complète aussi la liste, à lui seul.
            a = ouvrir()
            a._executer(service.Demande("DEMO", 2026, 12, self.racine, presences=self.presences), self.jira)
            self.assertEqual(a.travail["etat"], "fini")
            self.assertNotIn("personnes", a.travail["resultat"])
            self.assertEqual(a.config["equipes"]["DEMO"], {"b": "Bruno PETIT", "z": "Zoé ROUX"})

    def test_lecture_complementaire(self):
        """Semaine plus ancienne et relecture : seul ce qui manque est demandé, pour un résultat identique."""
        a, b = app.Application({"url": self.jira.url}), app.Application({"url": self.jira.url})
        vrai, demandes = Jira.chercher, []

        def noter(client, jql, *args, **k):
            demandes.append(jql)
            return vrai(client, jql, *args, **k)
        q = {"projet": "DEMO"}
        with mock.patch.object(Jira, "chercher", noter), mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 14, 8)):
            for x in (a, b):
                x.connexion({"url": self.jira.url, "jeton": demo.JETON})
            a.semaine({**q, "lundi": "2026-12-14"})
            del demandes[:]
            r = a.semaine({**q, "lundi": "2026-11-30"})
            self.assertRegex(demandes[0], r'\(updated >= "2026-11-22 00:00" AND updated < "2026-11-29 08:00" OR updated >= "-5m"\)')
            self.assertEqual(r, b.semaine({**q, "lundi": "2026-11-30"}))
            del demandes[:]
            a.semaine({**q, "lundi": "2026-12-07"})
            self.assertFalse([d for d in demandes if "updated" in d])
        # Recherche partielle refusée par Jira : lecture complète.
        def refuser(client, jql, *args, **k):
            if '"-' in jql:
                raise ErreurJira("Erreur Jira 400.")
            return vrai(client, jql, *args, **k)
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 14, 8)), mock.patch.object(Jira, "chercher", refuser):
            self.assertEqual(a.semaine({**q, "lundi": "2026-12-07", "actualiser": True})["epics"], b.semaine({**q, "lundi": "2026-12-07"})["epics"])
        # Un ticket modifié depuis remplace l'ancien, les autres sont gardés.
        with mock.patch.object(app, "maintenant", lambda: DT(2026, 12, 14, 9)), \
                mock.patch.object(Jira, "chercher", lambda c, jql, *args, **k: (demandes.append(jql) or
                                  [demo.ticket("DEMO-10", "Titre changé", DT(2026, 11, 30, 9), qui="a")], True) if "updated" in jql else vrai(c, jql, *args, **k)):
            r = a.semaine({**q, "lundi": "2026-12-07", "actualiser": True})
        self.assertIn('updated >= "-65m"', demandes[-1])
        self.assertEqual({t["cle"]: t["titre"] for e in r["epics"] for t in e["tickets"]}, {"DEMO-10": "Titre changé", "DEMO-11": "Validation du code postal"})

    def test_html_seul(self):
        self.generer(DT(2026, 12, 14, 8))
        self.assertEqual([f.name for f in self.d.dossier.iterdir()], [self.d.html.name])
        self.assertNotIn("Markdown", self.d.html.read_text("utf-8"))
        # Dossier d'une version antérieure : l'ancien Markdown est rangé avec la sauvegarde.
        self.d.ancien_md.write_text("ancien", "utf-8")
        r = self.generer(DT(2026, 12, 21, 12))
        self.assertFalse(self.d.ancien_md.exists())
        self.assertEqual((Path(r["sauvegarde"]) / self.d.ancien_md.name).read_text("utf-8"), "ancien")
        self.d.ancien_md.write_text("ancien", "utf-8")
        self.d.html.unlink()
        with self.assertRaisesRegex(service.ErreurRapport, "HTML manque"):
            self.generer(DT(2026, 12, 21, 12))

    def test_controle_avant_ecriture(self):
        vrai = rapport._semaine_html
        for avant, apres in (("16 h</td>", "17 h</td>"), ("DEMO-13</a>", "DEMO-99</a>")):
            with mock.patch.object(rapport, "_semaine_html", lambda *a: vrai(*a).replace(avant, apres, 1)):
                with self.assertRaisesRegex(service.ErreurRapport, "ne correspond pas"):
                    self.generer(DT(2026, 12, 14, 8))
        self.assertFalse(self.d.dossier.exists())

    def profil(self, **valeurs):
        """Application isolée, avec son profil et son dossier de rapports par défaut dans le dossier du test."""
        for nom, v in {"CONFIG": self.racine / "profil" / "config.json", "ANCIENNE_CONFIG": self.racine / "rien",
                       "DEPART": self.racine / "rien.ini", "VIDE": {**app.VIDE, "racine": str(self.racine / "Documents" / "Rapports")}, **valeurs}.items():
            m = mock.patch.object(app, nom, v)
            m.start()
            self.addCleanup(m.stop)

    def test_memoire_simultanee(self):
        self.profil()
        a = app.Application()
        a._retenir(url="https://jira.exemple.fr", projet="DEMO", jeton="CHIFFRE", exclusions="x")
        b, echecs = app.Application(), []  # une autre fenêtre

        def ecrire(x, i):
            try:
                for n in range(5):
                    x._completer("droits", {f"P{i}{n}": {"admin": True}})
                    x._retenir_equipe("DEMO", {f"{i}{n}": "Nom"})
            except Exception as e:
                echecs.append(repr(e))
        fils = [threading.Thread(target=ecrire, args=(a, i)) for i in range(6)]
        for f in fils:
            f.start()
        for f in fils:
            f.join()
        lu = app.Application().config
        self.assertEqual((echecs, lu["jeton"], lu["url"], lu["exclusions"], len(lu["droits"]), len(lu["equipes"]["DEMO"])),
                         ([], "CHIFFRE", "https://jira.exemple.fr", "x", 30, 30))
        # Une fenêtre ouverte avant ces changements ne les efface pas en enregistrant les siens.
        a._retenir(exclusions="saisi ailleurs", jeton="NOUVEAU", url="https://jira2.exemple.fr")
        b._retenir(mois="12")
        lu = app.Application().config
        self.assertEqual((lu["exclusions"], lu["jeton"], lu["url"], lu["mois"], len(lu["droits"])), ("saisi ailleurs", "NOUVEAU", "https://jira2.exemple.fr", "12", 30))
        self.assertEqual(sorted(f.name for f in app.CONFIG.parent.iterdir()), ["config.json", "reglages.ini", "verrou"])

    def test_memoire_abimee(self):
        self.profil()
        app.Application()._retenir(url="https://jira.exemple.fr", projet="DEMO", jeton="CHIFFRE")
        ini, abime = app.CONFIG.with_name("reglages.ini"), app.CONFIG.read_text("utf-8")[:40]
        a = app.Application()
        ini.write_text("", "utf-8")  # éditeur en train d'enregistrer
        a._retenir(mois="11")
        self.assertEqual((a.config["jeton"], a.config["url"]), ("CHIFFRE", "https://jira.exemple.fr"))
        self.assertIn("est vide", a.initial({})["alerte_reglages"])
        ini.unlink()
        self.assertEqual(a.initial({})["alerte_reglages"], "")
        self.assertEqual(app.Application().config["jeton"], "CHIFFRE")
        app.CONFIG.write_text(abime, "utf-8")
        b = app.Application()
        self.assertIn("abîmée", b.initial({})["information"])
        self.assertEqual(app.CONFIG.with_name("config-illisible.json").read_text("utf-8"), abime)
        self.assertEqual((b.config["url"], app.Application().initial({})["information"]), ("https://jira.exemple.fr", ""))

    def test_rapports_hors_application(self):
        ici = self.racine / "appli"
        (ici / "timesheet").mkdir(parents=True)
        (ici / "timesheet" / "interface.html").write_text("page", "utf-8")
        self.profil(ICI=ici)
        nouveau, ancien = Path(app.VIDE["racine"]), ici / "Rapports"

        def poser(dossier, nom, texte):
            f = dossier / "Timesheet" / "DEMO" / nom
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(texte, "utf-8")
            return f
        a = app.Application()
        self.assertEqual((a.initial({})["racine"], a.initial({})["information"], nouveau.exists()), (str(nouveau), "", False))
        f = poser(ancien, "nov.html", "novembre")
        a._retenir(racine=str(ancien))
        i = a.initial({})
        self.assertEqual(i["racine"], str(nouveau))
        self.assertIn("1 fichier(s)", i["information"])
        self.assertEqual((nouveau / "Timesheet/DEMO/nov.html").read_text("utf-8"), f.read_text("utf-8"))
        # Dossier remis dans l'application après une mise à jour : complété, sans rien remplacer, et une seule fois.
        (ancien / app.DEPLACE).unlink()
        poser(ancien, "dec.html", "décembre")
        poser(nouveau, "nov.html", "novembre, plus récent")
        i = app.Application().initial({})
        self.assertIn("1 fichier(s) copié(s)", i["information"])
        self.assertIn("nov.html", i["information"])
        self.assertEqual((nouveau / "Timesheet/DEMO/nov.html").read_text("utf-8"), "novembre, plus récent")
        self.assertEqual(app.Application().initial({})["information"], "")
        # Copie impossible : l'ancien dossier reste utilisé.
        (ancien / app.DEPLACE).unlink()
        poser(ancien, "oct.html", "octobre")
        a._retenir(racine=str(ancien))
        with mock.patch.object(app.shutil, "copy2", side_effect=OSError("disque plein")):
            i = app.Application().initial({})
        self.assertEqual(i["racine"], str(ancien))
        self.assertIn("disque plein", i["information"])
        # Dossier choisi par la personne : jamais touché.
        choisi = self.racine / "choisi"
        poser(choisi, "nov.html", "x")
        a._retenir(racine=str(choisi))
        i = app.Application().initial({})
        self.assertEqual((i["racine"], i["information"]), (str(choisi), ""))
        self.assertEqual([x.name for x in choisi.iterdir()], ["Timesheet"])

    def test_homonymes(self):
        noms = mock.patch.dict(demo.PERSONNES, {"b2": "Bruno PETIT"})
        noms.start()
        self.addCleanup(noms.stop)
        self.serveur.RequestHandlerClass.tickets = [demo.ticket("DEMO-1", "x", DT(2026, 12, 7, 9), [(DT(2026, 12, 8, 9), "assignee", "b2")], qui="b")]
        self.generer(DT(2026, 12, 14, 8))
        self.assertEqual(self.lignes(), {("Bruno PETIT (b)", "DEMO-1"): "8 h", ("Bruno PETIT (b2)", "DEMO-1"): "28 h"})  # jeudi à moitié absent
        self.assertIn("plusieurs comptes Jira portent ce nom", unescape(self.d.html.read_text("utf-8")))

    def test_erreur_imprevue(self):
        serveur, a = app.creer_serveur(0, {"url": self.jira.url})
        threading.Thread(target=serveur.serve_forever, daemon=True).start()
        self.addCleanup(serveur.server_close)
        self.addCleanup(serveur.shutdown)
        r = urllib.request.Request(f"http://127.0.0.1:{serveur.server_address[1]}/api/semaine", b'{"projet": null}', {"X-Cle": a.cle})
        with mock.patch.object(app.traceback, "print_exc") as trace, self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(r)
        self.assertEqual(e.exception.code, 500)
        self.assertIn("Erreur imprévue", json.loads(e.exception.read())["erreur"])
        trace.assert_called_once()

    def test_sans_conges(self):
        with self.assertRaises(service.ErreurRapport):
            self.generer(DT(2026, 12, 14, 8), presences=None)
        self.generer(DT(2026, 12, 14, 8), presences=None, motif_sans_conges="SharePoint fermé")
        self.assertIn("Non vérifiés (SharePoint fermé)", unescape(self.d.html.read_text("utf-8")))

    def test_memorisation(self):
        config = self.racine / "profil" / "config.json"
        faux = {"disponible": lambda: True, "chiffrer": lambda t, u: u + "|" + t[::-1],
                "dechiffrer": lambda t, u: t.split("|")[1][::-1]}
        url = self.jira.url
        with mock.patch.object(app, "CONFIG", config), mock.patch.object(app, "ANCIENNE_CONFIG", self.racine / "rien"), \
                mock.patch.multiple(coffre, **faux):
            a = app.Application()
            self.assertTrue(a.connexion({"url": url + "/", "jeton": demo.JETON, "memoriser": True})["memorise"])
            a.semaines({"projet": "DEMO", "mois": "12", "annee": "2026", "racine": str(self.racine), "portee": "equipe", "exclusions": "x ; 2026-07-01"})
            self.assertNotIn(demo.JETON, config.read_text("utf-8"))
            b = app.Application()
            i = b.initial({})
            self.assertNotIn("jeton", i)
            self.assertEqual((i["projet"], i["mois"], i["annee"], i["exclusions"]), ("DEMO", "12", "2026", "x ; 2026-07-01"))
            self.assertTrue(b.connexion({"url": url, "jeton": ""})["memorise"])
            with self.assertRaisesRegex(ErreurJira, "a changé"):
                b.connexion({"url": "https://autre.exemple.fr", "jeton": ""})
            b.connexion({"url": url, "jeton": demo.JETON, "memoriser": False})
            self.assertEqual(json.loads(config.read_text("utf-8"))["jeton"], "")
            b.oublier({})
            self.assertEqual(app.Application().initial({})["projet"], "")

    def test_lecture_memorisee(self):
        config, f = self.racine / "config.json", self.racine / "g.xlsx"
        f.write_bytes(demo.classeur(demo.grille_demo(L)))
        q = {"onglets": ["Presences"], "legende": {"present": "1", "absent": "C a", "demi": "0,5"}}
        lien = SharePoint.DOC
        with mock.patch.object(app, "CONFIG", config), mock.patch.object(app, "ANCIENNE_CONFIG", self.racine / "rien"):
            a = app.Application()
            with mock.patch.object(app.sharepoint, "lire_par_excel", lambda l, d: (f.read_bytes(), "g.xlsx", l)):
                a.sharepoint_excel({"lien": lien})
            a.grille(q)
            i = app.Application().initial({})
            self.assertEqual((i["lecture_conges"], i["lien_conges"], i["onglets"], i["legende"]),
                             ("sharepoint_excel", lien, ["Presences"], q["legende"]))
            a.classeur_chemin({"chemin": str(f)})
            self.assertEqual(app.Application().initial({})["lecture_conges"], "classeur_chemin")
            a.classeur_envoye(f.read_bytes(), "g.xlsx")
            self.assertEqual(app.Application().initial({})["lecture_conges"], "")

    def test_fichier_de_reglages(self):
        config, url = self.racine / "config.json", self.jira.url
        ini = self.racine / "reglages.ini"
        faux = dict(disponible=lambda: True, chiffrer=lambda t, u: "chiffré:" + t[::-1], dechiffrer=lambda t, u: t[8:][::-1])
        with mock.patch.object(app, "CONFIG", config), mock.patch.object(app, "ANCIENNE_CONFIG", self.racine / "rien"), \
                mock.patch.multiple(coffre, **faux), mock.patch.object(app.sharepoint, "excel_possible", lambda: True):
            i = app.Application().initial({})
            self.assertEqual((i["url"], i["lecture_conges"], i["jeton_memorise"]), ("", "", False))
            texte = ini.read_text("utf-8-sig")
            for cle, valeur in (("adresse", url + "/"), ("jeton", demo.JETON), ("projet", "demo"), ("lien", "https://e.sharepoint.com/a%20b.xlsm?x=1"),
                                ("onglet", "Equipe A 2026"), ("codes_absent", "C a rtt")):
                texte = re.sub(rf"(?m)^{cle} =.*$", lambda m: f"{cle} = {valeur}", texte, count=1)
            ini.write_text(texte, "utf-8")
            a = app.Application()
            i = a.initial({})
            self.assertEqual((i["url"], i["projet"], i["lien_conges"], i["prefixe_onglets"], i["legende"], i["lecture_conges"], i["jeton_memorise"]),
                             (url, "DEMO", "https://e.sharepoint.com/a%20b.xlsm?x=1", "Equipe A", {"absent": "C a rtt"}, "sharepoint_excel", True))
            self.assertNotIn(demo.JETON, ini.read_text("utf-8-sig") + config.read_text("utf-8"))
            self.assertTrue(a.connexion({"url": url, "jeton": ""})["memorise"])
            # Modifié pendant que l'application tourne : repris au rechargement, pas écrasé, même à une date identique
            # (l'horloge des fichiers de Windows avance par pas de 15 ms).
            date = ini.stat().st_mtime_ns
            ini.write_text(ini.read_text("utf-8-sig").replace("projet = DEMO", "projet = AUTRE"), "utf-8-sig")
            os.utime(ini, ns=(date, date))
            a._retenir(annee="2027")
            self.assertEqual((a.config["projet"], a.config["annee"]), ("AUTRE", "2027"))
            # Illisible : signalé, laissé tel quel, réglages précédents conservés.
            ini.write_text("n'importe quoi", "utf-8")
            i = a.initial({})
            self.assertIn("illisible", i["alerte_reglages"])
            a._retenir(annee="2028")
            self.assertEqual((ini.read_text("utf-8"), a.config["projet"]), ("n'importe quoi", "AUTRE"))
            a.oublier({})
            self.assertNotIn(url, ini.read_text("utf-8-sig") + config.read_text("utf-8"))

    def test_aucun_reglage_en_double(self):
        config, ini, url = self.racine / "config.json", self.racine / "reglages.ini", self.jira.url
        faux = dict(disponible=lambda: True, chiffrer=lambda t, u: "chiffré:" + t[::-1], dechiffrer=lambda t, u: t[8:][::-1])
        reglages_ = dict(projet="DEMO", lien_conges="https://e.sharepoint.com/a.xlsm", dossier_conges="Dossier X", chemin_conges="g.xlsx",
                         prefixe_onglets="Equipe A", colonne_nom="C", ligne_nom="8", legende={"present": "1", "absent": "C rtt", "demi": "0,5"})
        internes = dict(exclusions="compte_x", correspondances={"A": "B"}, lecture_conges="classeur_chemin", portee="equipe",
                        droits={"DEMO": {"admin": True, "verifie": "2026-12-30T10:00:00"}})
        with mock.patch.object(app, "CONFIG", config), mock.patch.object(app, "ANCIENNE_CONFIG", self.racine / "rien"), \
                mock.patch.multiple(coffre, **faux):
            # Un config.json d'une version antérieure répète tout : il est allégé sans rien perdre.
            config.write_text(json.dumps({"url": url, "utilisateur": "", "jeton": faux["chiffrer"](demo.JETON, url), "compte": "a",
                                          "onglets": ["Equipe A 2026"], **reglages_, **internes}), "utf-8")
            attendu = {**reglages_, **internes, "url": url, "jeton": faux["chiffrer"](demo.JETON, url), "compte": "a"}
            for _ in range(3):
                a = app.Application()
                a.initial({})
                self.assertEqual({k: a.config[k] for k in attendu}, attendu)
                a._retenir()
                interne = json.loads(config.read_text("utf-8"))
                self.assertFalse(set(interne) & (app.DANS_REGLAGES | {"onglets"}))
                texte = config.read_text("utf-8")
                for v in (url, "sharepoint", "Dossier X", "g.xlsx", "Equipe A", "C rtt"):
                    self.assertNotIn(v, texte)
                    self.assertEqual(ini.read_text("utf-8-sig").count(v), 1)
            self.assertTrue(a.connexion({"url": url, "jeton": ""})["memorise"])
            # Un autre Jira écrit à la main : le jeton et les droits de l'ancien ne le suivent pas.
            ini.write_text(ini.read_text("utf-8-sig").replace(url, "https://autre.exemple.fr"), "utf-8-sig")
            b = app.Application()
            self.assertEqual((b.config["jeton"], b.config["droits"], b.config["exclusions"]), ("", {}, "compte_x"))
            # Fichier abîmé puis corrigé : rien n'est perdu.
            b._retenir(jeton="chiffré:x")
            bon = ini.read_text("utf-8-sig")
            ini.write_text("n'importe quoi", "utf-8")
            app.Application()._retenir(annee="2027")
            ini.write_text(bon, "utf-8-sig")
            c = app.Application()
            self.assertEqual((c.config["jeton"], c.config["projet"], c.config["lecture_conges"]), ("chiffré:x", "DEMO", "classeur_chemin"))

    def test_defauts_et_onglets_fixes(self):
        config, defaut = self.racine / "config.json", self.racine / "livre.ini"
        defaut.write_text("[jira]\nprojet = EQUIPE\n[conges]\nonglet = Equipe A\ncodes_absent = C rtt\n", "utf-8")
        q = {"mois": "12", "annee": "2026"}
        with mock.patch.object(app, "CONFIG", config), mock.patch.object(app, "ANCIENNE_CONFIG", self.racine / "rien"), \
                mock.patch.object(app, "DEPART", defaut):
            a = app.Application()
            i = a.initial({})
            self.assertEqual((i["projet"], i["prefixe_onglets"], i["legende"], i["jeton_memorise"]), ("EQUIPE", "Equipe A", {"absent": "C rtt"}, False))
            self.assertFalse(defaut.exists())
            self.assertIn("projet = EQUIPE", (self.racine / "reglages.ini").read_text("utf-8-sig"))
            a._retenir(projet="AUTRE")
            # Nouvelle version livrée : les champs vides sont complétés, le reste est gardé et signalé.
            defaut.write_text("[jira]\nprojet = EQUIPE\n[conges]\nligne_nom = 8\n", "utf-8")
            i = app.Application().initial({})
            self.assertEqual((i["projet"], i["ligne_nom"], defaut.exists()), ("AUTRE", "8", False))
            self.assertIn("EQUIPE", i["alerte_reglages"])
            a._relire_reglages()
            defaut.write_text("[jira]\njeton = secret\n", "utf-8")
            self.assertIn("jeton", app.Application().initial({})["alerte_reglages"])
            self.assertTrue(defaut.exists())
            defaut.write_text("n'importe quoi", "utf-8")
            c = app.Application()
            self.assertIn("illisible", c.initial({})["alerte_reglages"])
            c._retenir(projet="TROIS")  # les réglages de la personne restent enregistrés
            self.assertIn("projet = TROIS", (self.racine / "reglages.ini").read_text("utf-8-sig"))
            a._retenir(projet="AUTRE")
            defaut.unlink()
            self.assertEqual(app.Application().initial({})["projet"], "AUTRE")  # le choix de la personne l'emporte
            a.classeur = Classeur(demo.classeur(demo.grille_demo(L), "Equipe A 2026"), "g.xlsx")
            a.choix_onglets({"fixes": ["Equipe A 2026", "Disparu"], "nom": "Equipe A"})
            self.assertEqual(a.onglets({**q, "annee": "2031"}), {"onglets": ["Equipe A 2026"], "manquants": ["Disparu"], "prefixe": ""})
            b = app.Application()
            self.assertEqual(b.initial({})["onglets_fixes"], ["Equipe A 2026", "Disparu"])
            self.assertIn("onglets_fixes = Equipe A 2026; Disparu", (self.racine / "reglages.ini").read_text("utf-8-sig"))
            self.assertEqual(b.choix_onglets({"nom": "Equipe B 2026"})["nom"], "Equipe B")
            self.assertEqual(app.Application().config["onglets_fixes"], [])

    def test_prefixe_retenu(self):
        a = app.Application({"url": self.jira.url})
        q = {"mois": "12", "annee": "2026"}
        self.assertIsNone(a.onglets(q)["onglets"])
        a.classeur = Classeur(demo.classeur(demo.grille_demo(L), "Equipe A 2026"), "g.xlsx")
        a.grille({"onglets": ["Equipe A 2026"], "legende": {"present": "1", "absent": "C a", "demi": "0,5"}})
        self.assertEqual(a.config["prefixe_onglets"], "Equipe A")
        a.classeur._feuilles.update({"Autre 2026": "", "Equipe A 2027": ""})
        self.assertEqual(a.onglets(q)["onglets"], ["Equipe A 2026", "Equipe A 2027"])
        a._retenir(prefixe_onglets="")  # réglages d'une version antérieure : déduit du dernier onglet lu
        self.assertEqual(a.onglets({"mois": "3", "annee": "2026"})["onglets"], ["Equipe A 2026"])

    def test_profil_conserve(self):
        config, url = self.racine / "config.json", self.jira.url
        q = {"projet": "DEMO", "mois": "12", "annee": "2026", "racine": str(self.racine), "portee": "equipe"}
        vrai, appels = Jira.administre, []

        def compter(jira, cle):
            appels.append(cle)
            return vrai(jira, cle)
        with mock.patch.object(app, "CONFIG", config), mock.patch.object(app, "ANCIENNE_CONFIG", self.racine / "rien"), \
                mock.patch.object(Jira, "administre", compter):
            a = app.Application()
            self.assertIsNone(a.droits(q)["admin"])
            a.connexion({"url": url, "jeton": demo.JETON})
            self.assertTrue(a.droits(q)["admin"])
            b = app.Application()  # nouveau lancement
            self.assertTrue(b.droits(q)["admin"])
            b.connexion({"url": url, "jeton": demo.JETON})
            for _ in range(3):
                b.droits(q), b.semaines(q), b._personnes(q)
            self.assertEqual(len(appels), 1)
            self.serveur.RequestHandlerClass.admin = False
            self.assertFalse(b.droits({**q, "forcer": True})["admin"])
            with self.assertRaisesRegex(ErreurJira, "réservé aux administrateurs"):
                b.semaines(q)
            self.assertEqual(len(appels), 2)
            self.serveur.RequestHandlerClass.admin = True
            with mock.patch.object(app, "maintenant", lambda: DT.now() + timedelta(31)):
                self.assertTrue(b.droits(q)["admin"])
            self.assertEqual(len(appels), 3)
            with mock.patch.object(Jira, "moi", lambda s: {"nom": "Autre", "ids": {"z"}}):
                b.connexion({"url": url, "jeton": demo.JETON})
            self.assertEqual(b.config["droits"], {})

    def test_tampons_windows(self):
        """Passage des tampons à DPAPI, avec une bibliothèque simulée."""
        import ctypes
        gardes = []

        def inverser(entree, _, sel, *reste):
            e, sortie = entree._obj, reste[-1]._obj
            t = ctypes.create_string_buffer(ctypes.string_at(e.donnees, e.taille)[::-1])
            gardes.append(t)
            sortie.taille, sortie.donnees = e.taille, ctypes.addressof(t)
            return 1
        bib = mock.Mock(CryptProtectData=mock.Mock(side_effect=inverser), CryptUnprotectData=mock.Mock(side_effect=inverser))
        with mock.patch.object(ctypes, "WinDLL", lambda *a, **k: bib, create=True):
            c = coffre.chiffrer("jeton é", "https://j")
            self.assertEqual(coffre.dechiffrer(c, "https://j"), "jeton é")
        self.assertEqual(bib.LocalFree.call_count, 2)

    def test_acces(self):
        with self.assertRaises(ErreurJira) as c:
            Jira(self.jira.url, "secret-faux", pause=0).moi()
        self.assertNotIn("secret-faux", str(c.exception))
        with self.assertRaises(ErreurJira):
            Jira("http://jira.exemple.fr", "x")


if __name__ == "__main__":
    unittest.main()
