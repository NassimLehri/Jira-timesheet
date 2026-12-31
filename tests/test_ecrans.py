"""Les écrans, dans un vrai navigateur, avec un Jira fictif et une date fixe.

Ces tests demandent Playwright (pip install playwright), dont l'application n'a pas besoin ; sans lui, ils sont ignorés.
NAVIGATEUR : « msedge » (par défaut sous Windows), « chrome », ou chemin d'un navigateur Chromium.
"""
import os
import re
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app
import demo
from timesheet import coffre

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    if os.environ.get("ECRANS_OBLIGATOIRES"):
        raise
    sync_playwright = None

L = date(2026, 12, 7)
MERCREDI = datetime(2026, 12, 16, 15)
PANNE = {"status": 400, "content_type": "application/json", "body": '{"erreur": "Jira ne répond pas."}'}


@unittest.skipUnless(sync_playwright, "Playwright n'est pas installé")
class Ecrans(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        nom = os.environ.get("NAVIGATEUR") or ("msedge" if sys.platform == "win32" else "chrome")
        cls.navigateur = cls.pw.chromium.launch(**({"executable_path": nom} if os.path.exists(nom) else {"channel": nom}))
        cls.addClassCleanup(cls.navigateur.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dossier = Path(tmp.name)
        self.faux, self.jira = demo.servir(demo.jeu(L))
        self.addCleanup(self.faux.server_close)
        self.addCleanup(self.faux.shutdown)
        for objet, nom, v in ((app, "maintenant", lambda: MERCREDI), (demo, "maintenant", lambda: MERCREDI),
                              (app, "CONFIG", self.dossier / "profil" / "config.json"), (app, "ANCIENNE_CONFIG", self.dossier / "rien"),
                              (app, "DEPART", self.dossier / "rien.ini"), (app, "VIDE", {**app.VIDE, "racine": str(self.dossier / "Rapports")}),
                              (coffre, "disponible", lambda: True), (coffre, "chiffrer", lambda t, u: "chiffré:" + t[::-1]),
                              (coffre, "dechiffrer", lambda t, u: t[8:][::-1])):
            m = mock.patch.object(objet, nom, v)
            m.start()
            self.addCleanup(m.stop)
        self.erreurs = []
        self.addCleanup(lambda: self.assertEqual(self.erreurs, []))  # aucune erreur de script pendant le test

    # --- Gestes de la personne

    def ouvrir(self, horloge=False):
        """Lance l'application et ouvre sa page, comme lancer.bat. horloge : le test fait avancer le temps lui-même."""
        serveur, self.app = app.creer_serveur()
        threading.Thread(target=serveur.serve_forever, daemon=True).start()
        self.addCleanup(serveur.server_close)
        self.addCleanup(serveur.shutdown)
        contexte = self.navigateur.new_context(viewport={"width": 1280, "height": 800}, locale="fr-FR", timezone_id="Europe/Paris")
        self.addCleanup(contexte.close)
        contexte.set_default_timeout(15000)
        self.page = p = contexte.new_page()
        self.surveiller(p)
        if horloge:
            p.clock.install(time=MERCREDI)
        else:  # date fixe seulement : l'horloge de Playwright cacherait les erreurs des minuteries
            p.add_init_script("const Vraie = Date; Date = class extends Vraie { constructor(...a) { super(...(a.length ? a : [Date.now()])); } "
                              f"static now() {{ return new Vraie('{MERCREDI.isoformat()}').getTime(); }} }};")
        self.adresse = f"http://127.0.0.1:{serveur.server_address[1]}"
        p.goto(self.adresse + "/")
        expect(p.locator("#version")).to_have_text(f"Version {app.VERSION}.")
        return p

    def surveiller(self, p):
        p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        p.on("console", lambda m: self.erreurs.append(m.text) if m.type == "error" and "Security Policy" in m.text else None)

    def connecter(self, jeton=demo.JETON):
        p = self.page
        p.fill("#url", self.jira)
        p.fill("#jeton", jeton)
        p.fill("#projet", "DEMO")
        p.click("#f-connexion button.principal")

    def pret(self, horloge=False):
        """Application réglée, semaine du 7 décembre affichée (la suivante, en cours, est vide pour Alice)."""
        p = self.ouvrir(horloge)
        self.connecter()
        expect(p.locator("#etat-jira")).to_have_text("✓ Fait")
        p.check("[name=conges][value=non]")
        p.fill("#motif-sans", "Fichier fermé")
        p.click("#voir-semaine")
        expect(p.locator("#s-frise")).to_contain_text("Aucun ticket à votre nom")
        p.click("#s-avant")
        expect(p.locator("#s-frise details.epic").first).to_be_visible()
        return p

    def textes(self, selecteur):
        return [t.strip() for t in self.page.locator(selecteur).all_text_contents()]

    # --- Réglages

    def test_premier_lancement(self):
        """Le bilan dit ce qui manque, puis que tout est réglé."""
        p = self.ouvrir()
        expect(p.locator("#point")).to_have_text("3 à compléter")
        expect(p.locator("#bilan-liste")).to_contain_text("saisissez l’adresse de Jira")
        expect(p.locator("#t-rapport")).to_be_hidden()
        self.connecter("mauvais-jeton")
        expect(p.locator("#m-connexion")).to_contain_text("jeton invalide ou expiré")
        expect(p.locator("#bilan-liste")).to_contain_text("la connexion a échoué")
        self.connecter()
        expect(p.locator("#m-connexion")).to_contain_text("Connexion établie : Alice MARTIN")
        expect(p.locator("#etat-projet")).to_have_text("✓ Fait")
        expect(p.locator("#point")).to_have_text("1 à compléter")
        p.click("#local summary")
        p.set_input_files("#fichier", {"name": "conges.xlsx", "mimeType": "application/octet-stream",
                                       "buffer": demo.classeur(demo.grille_demo(L), "Equipe 2026")})
        expect(p.locator("#point")).to_have_text("✓")
        expect(p.locator("#bilan-titre")).to_have_text("✓ Tout est réglé")
        self.assertTrue(p.is_checked("#onglets input"))
        # Un code que la légende ne connaît pas : signalé, et la ligne du bilan mène au cadre.
        p.fill("#l-absent", "X")
        p.locator("#l-absent").blur()
        expect(p.locator("#etat-conges")).to_have_text("✓ Fait, à vérifier")
        p.click("#bilan-liste button")
        expect(p.locator("#lien")).to_be_focused()

    def test_lancement_suivant(self):
        """Tout est mémorisé : la semaine s'affiche sans rien ressaisir, et Jira en panne n'efface rien."""
        self.pret()
        p = self.ouvrir()
        expect(p.locator("#s-frise")).to_contain_text("Aucun ticket à votre nom")  # semaine en cours, lue dans Jira
        expect(p.locator("#point")).to_have_text("✓")
        p.click("#t-reglages")
        expect(p.locator("#resume-jira")).to_contain_text(self.jira)
        self.assertEqual(p.input_value("#jeton"), "")

    def test_information_en_haut_de_page(self):
        app.CONFIG.parent.mkdir(parents=True)
        app.CONFIG.write_text("{ab", "utf-8")
        p = self.ouvrir()
        expect(p.locator("#bandeau-info")).to_contain_text("La mémoire de l'application était abîmée")

    def test_erreur_imprevue(self):
        p = self.ouvrir()
        with mock.patch.object(app, "Jira", side_effect=TypeError("x")), mock.patch.object(app.traceback, "print_exc"):
            self.connecter()
            expect(p.locator("#m-connexion")).to_contain_text("Erreur imprévue dans l'application (TypeError)")

    # --- Semaines

    def test_ma_semaine(self):
        p = self.pret()
        expect(p.locator("#s-titre")).to_have_text("Semaine du 7 au 11 décembre 2026")
        expect(p.locator("#s-phrase")).to_contain_text("Vous étiez surtout sur « Refonte du parcours d'inscription »")
        # Epics repliés ; un clic montre les tickets, un autre le détail.
        expect(p.locator("#s-frise details.ticket").first).to_be_hidden()
        p.click("#s-plis")
        expect(p.locator("#s-plis")).to_have_text("Tout replier")
        self.assertRegex(" ".join(self.textes("#s-frise details.ticket")), "DEMO-10.*DEMO-11")
        p.click("#s-plis")
        expect(p.locator("#s-frise details.ticket").first).to_be_hidden()
        p.focus("#s-frise details.epic summary")
        p.keyboard.press("Enter")
        expect(p.locator("#s-frise details.ticket").first).to_be_visible()
        p.click("#s-apres")
        expect(p.locator("#s-titre")).to_have_text("Semaine du 14 au 18 décembre 2026")
        expect(p.locator("#s-frise")).to_contain_text("Aucun ticket à votre nom")
        expect(p.locator("#s-apres")).to_be_disabled()

    def test_actualisation_et_panne(self):
        p, demandes, panne = self.pret(horloge=True), [], []

        def intercepter(route):
            if '"actualiser":true' in (route.request.post_data or ""):
                demandes.append(1)
                if panne:
                    return route.fulfill(**PANNE)
            route.continue_()
        p.route("**/api/semaine", intercepter)
        p.click("#s-plis")
        p.clock.run_for(4 * 60 * 1000)
        self.assertEqual(len(demandes), 0)
        with p.expect_response("**/api/semaine"):
            p.clock.run_for(90 * 1000)
        expect(p.locator("#s-frise details.epic[open]").first).to_be_visible()  # la relecture ne replie rien
        panne.append(1)
        p.clock.run_for(330 * 1000)
        expect(p.locator("#m-semaine")).to_contain_text("Actualisation impossible, affichage de")
        expect(p.locator("#s-frise details.ticket").first).to_be_visible()

    def test_semaine_des_autres(self):
        p = self.pret()
        expect(p.locator("#t-semaine")).to_have_text("Semaines")
        expect(p.locator("#s-qui option")).to_have_text(["Moi", "Bruno PETIT", "Chloé DURAND", "compte_auto"])
        p.select_option("#s-qui", label="Bruno PETIT")
        expect(p.locator("#s-phrase")).to_contain_text("Bruno PETIT était surtout sur")
        self.assertNotIn("DEMO-10", " ".join(self.textes("#s-frise")))
        # Noms indisponibles : la semaine reste lisible, et un bouton permet de réessayer.
        p.route("**/api/equipe", lambda r: r.fulfill(**PANNE))
        p.reload()
        expect(p.locator("#s-etat-qui")).to_contain_text("Noms indisponibles")
        p.unroute("**/api/equipe")
        p.click("#s-noms")
        expect(p.locator("#s-qui option")).to_have_count(4)
        expect(p.locator("#s-noms")).to_be_hidden()

    def test_non_administrateur(self):
        self.faux.RequestHandlerClass.admin = False
        p = self.pret()
        for cache in ("#t-rapport", "#s-zone-qui", "#zone-racine"):
            expect(p.locator(cache)).to_be_hidden()
        expect(p.locator("#t-semaine")).to_have_text("Ma semaine")
        p.focus("#t-semaine")
        p.keyboard.press("ArrowRight")  # saute l'onglet masqué
        expect(p.locator("#vue-reglages")).to_be_visible()
        expect(p.locator("#aide-portee")).to_contain_text("non-administrateur")
        # L'écran n'est pas la seule protection : la demande directe est refusée aussi.
        refus = p.evaluate("api('equipe', {projet: 'DEMO'}).then(() => 'accepté', e => e.message)")
        self.assertIn("réservée aux administrateurs", refus)

    # --- Rapport

    def test_rapport_equipe(self):
        p = self.pret()
        p.click("#t-rapport")
        p.check("[name=portee][value=equipe]")
        expect(p.locator("#m-equipe")).to_have_text("4 sur 4 personnes incluses dans le rapport.")
        p.click("#noms-aucun")
        p.click("#analyser")
        expect(p.locator("#m-generer")).to_contain_text("Cochez au moins une personne")
        p.click("#noms-tous")
        p.locator("#noms label", has_text="compte_auto").click()
        expect(p.locator("#m-equipe")).to_have_text("3 sur 4 personnes incluses dans le rapport.")
        p.click("#analyser")
        expect(p.locator("#semaines .semaine")).to_have_count(2)
        self.generer()
        with p.expect_popup() as nouvelle:
            p.click("#resultat a")
        r = nouvelle.value
        self.surveiller(r)
        expect(r.locator("#person-filter option")).to_have_text(["Toutes les personnes", "Alice MARTIN", "Bruno PETIT", "Chloé DURAND"])
        r.select_option("#person-filter", "Bruno PETIT")
        self.assertEqual({t for t in r.locator(".person-group:visible .person-name").all_text_contents()}, {"Bruno PETIT"})
        r.click("#filter-reset")
        expect(r.locator(".person-group:visible .person-name", has_text="Alice MARTIN").first).to_be_visible()
        r.close()
        # Deuxième passage : la semaine archivée est conservée, sauf si on la coche.
        p.click("#analyser")
        archive = p.locator("#semaines .semaine", has_text="7 au 13 décembre")
        expect(archive).to_contain_text("Conservée à l’identique")
        expect(p.locator("#zone-motif")).to_be_hidden()
        archive.locator("input").check()
        expect(p.locator("#zone-motif")).to_be_visible()
        self.generer()
        expect(p.locator("#resultat")).to_contain_text(re.compile("Semaine du 7 décembre : corrigée"))
        expect(p.locator("#resultat")).to_contain_text("Version précédente")

    def generer(self):
        p = self.page
        p.click("#generer")
        expect(p.locator("#m-generer")).to_have_text("Rapport généré et contrôlé.")

    # --- Mise en page

    def test_petit_ecran(self):
        """Aucun écran ne déborde en largeur, sur téléphone comme sur ordinateur."""
        p = self.pret()
        p.click("#s-plis")
        for largeur in (360, 390, 1280):
            p.set_viewport_size({"width": largeur, "height": 800})
            for onglet in ("semaine", "rapport", "reglages"):
                with self.subTest(largeur=largeur, onglet=onglet):
                    p.click(f"#t-{onglet}")
                    expect(p.locator(f"#vue-{onglet}")).to_be_visible()
                    self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)


if __name__ == "__main__":
    unittest.main()
