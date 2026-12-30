"""Jira fictif (format Data Center, API v2) et classeur de congés fictif, pour essayer et tester."""
import gzip
import io
import json
import re
import threading
import zipfile
from datetime import date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape

from timesheet.calendrier import maintenant, vers_paris
from datetime import timezone

JETON = "jeton-demo"
PERSONNES = {"a": "Alice MARTIN", "b": "Bruno PETIT", "c": "Chloé DURAND", "svc": "compte_auto"}
STATUTS = {"TO DO": "1", "In Progress": "2", "In Review": "3", "Done": "4"}


def _iso(t):
    # Décalage de Paris pour cet instant local.
    for h in (1, 2):
        utc = (t - timedelta(hours=h)).replace(tzinfo=timezone.utc)
        if vers_paris(utc) == t:
            return f"{t:%Y-%m-%dT%H:%M:%S}.000+0{h}00"
    return f"{t:%Y-%m-%dT%H:%M:%S}.000+0100"


def ticket(cle, titre, cree, evenements=(), type_="Task", epic=None, parent=None, sprints=(), qui=None, statut="TO DO",
           maj=None, base="", version=None):
    """evenements : [(instant, champ, valeur)] ; champs assignee, status, resolution."""
    cour = {"assignee": qui, "status": statut, "resolution": None}
    histoires = []
    for i, (t, champ, val) in enumerate(sorted(evenements, key=lambda e: e[0])):
        def paire(v):
            if v is None:
                return None, None
            if champ == "assignee":
                return v, PERSONNES[v]
            return (STATUTS[v] if champ == "status" else "10000"), v
        (de, den), (vers, versn) = paire(cour[champ]), paire(val)
        histoires.append({"id": str(i), "created": _iso(t), "items": [
            {"field": champ, "from": de, "fromString": den, "to": vers, "toString": versn}]})
        cour[champ] = val
    qui = cour["assignee"]
    f = {"summary": titre, "issuetype": {"name": type_, "iconUrl": base + "/icone.png"}, "created": _iso(cree),
         "updated": _iso(maj or max([cree, *(e[0] for e in evenements)])),
         "status": {"id": STATUTS[cour["status"]], "name": cour["status"]},
         "resolution": {"id": "10000", "name": cour["resolution"]} if cour["resolution"] else None,
         "assignee": {"key": qui, "name": PERSONNES[qui].lower(), "displayName": PERSONNES[qui]} if qui else None,
         "customfield_1": epic, "customfield_3": [{"name": version}] if version else None,
         "customfield_2": [f"com.atlassian.greenhopper.service.sprint.Sprint@1f[id=7,rapidViewId=2,state=ACTIVE,name={s},"
                           "startDate=2026-12-01T09:00:00.000+01:00,sequence=7]" for s in sprints] or None}
    if parent:
        f["parent"] = {"key": parent}
    return {"key": cle, "fields": f, "changelog": {"total": len(histoires), "histories": histoires}}


def jeu(lundi, base=""):
    """Une dizaine de tickets autour de la semaine du lundi donné."""
    def j(n, h=9, m=0):
        return datetime.combine(lundi + timedelta(n), time(h, m))
    E1, E2 = "DEMO-1", "DEMO-2"
    s = ("Sprint 12",)
    fini = lambda t: [(t, "status", "Done"), (t, "resolution", "Fixed")]
    return [
        ticket(E1, "Refonte du parcours d'inscription", j(-60), type_="Epic", version="Version 2.4", maj=j(0), base=base),
        ticket(E2, "Amélioration continue | technique", j(-60), type_="Epic", base=base),
        ticket("DEMO-10", "Formulaire d'adresse [mobile]", j(-7), [(j(0, 10), "status", "In Progress"),
               (j(2, 15), "status", "In Review"), *fini(j(3, 11, 30))], "Story", E1, sprints=s, qui="a", base=base),
        ticket("DEMO-11", "Validation du code postal", j(-6), [(j(1, 9, 30), "status", "In Progress"),
               (j(2, 13), "assignee", "b")], "Sub-task", parent="DEMO-10", sprints=s, qui="a", base=base),
        ticket("DEMO-12", "Mettre à jour <Node> & pnpm", j(1, 11), [(j(1, 14), "status", "In Progress"),
               *fini(j(1, 16)), (j(3, 10), "status", "In Progress"), (j(3, 10), "resolution", None)],
               epic=E2, sprints=("Sprint 11", "Sprint 12"), qui="b", base=base),
        ticket("DEMO-13", "Rejet de certaines adresses à l'import", j(0, 9), [(j(0, 14), "assignee", "c"),
               (j(1, 9), "status", "In Progress")], "Anomalie", qui=None, base=base),
        ticket("DEMO-14", "Contrôle automatique nocturne", j(-3), [(j(0), "status", "In Progress")], qui="svc", base=base),
        ticket("DEMO-15", "Ancien ticket terminé, commenté récemment", j(-50), fini(j(-40)), qui="a", maj=j(1), base=base),
    ]


CHAMPS = [
    {"id": "customfield_1", "name": "Epic Link", "schema": {"custom": "com.pyxis.greenhopper.jira:gh-epic-link"}},
    {"id": "customfield_2", "name": "Sprint", "schema": {"custom": "com.pyxis.greenhopper.jira:gh-sprint"}},
    {"id": "customfield_3", "name": "Version souhaitée", "schema": {"custom": "x:multiversion"}},
]


class FauxJira(BaseHTTPRequestHandler):
    tickets, admin = [], True

    def log_message(self, *a):
        pass

    def _rep(self, code, objet):
        corps = json.dumps(objet).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        if "gzip" in self.headers.get("Accept-Encoding", ""):
            corps = gzip.compress(corps)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        chemin = u.path.removeprefix("/rest/api/2/")
        if self.headers.get("Authorization") != "Bearer " + JETON:
            return self._rep(401, {})
        if chemin == "myself":
            return self._rep(200, {"key": "a", "name": PERSONNES["a"].lower(), "displayName": PERSONNES["a"]})
        if chemin == "mypermissions" and q.get("projectKey") == "DEMO":
            return self._rep(200, {"permissions": {"ADMINISTER_PROJECTS": {"havePermission": self.admin}}})
        if chemin == "project/DEMO":
            return self._rep(200, {"name": "Projet de démonstration"})
        if chemin == "user" and q.get("key") in PERSONNES:
            return self._rep(200, {"key": q["key"], "name": PERSONNES[q["key"]].lower(), "displayName": PERSONNES[q["key"]]})
        if chemin == "status":
            return self._rep(200, [{"id": i, "name": n, "statusCategory": {"key": {"1": "new", "4": "done"}.get(i, "indeterminate")}}
                                   for n, i in STATUTS.items()])
        if chemin == "field":
            return self._rep(200, CHAMPS)
        if chemin == "search":
            jql, sel = q["jql"], self.tickets
            # « A ET avant B, OU depuis N minutes » : les trois formes demandées par l'application.
            depuis, avant, recent = (re.search(m, jql) for m in (r'updated >= "(\d[^"]+)"', r'updated < "([^"]+)"', r'updated >= "-(\d+)m"'))
            if depuis or recent:
                bornes = [(datetime.strptime(depuis[1], "%Y-%m-%d %H:%M"), datetime.strptime(avant[1], "%Y-%m-%d %H:%M") if avant else datetime.max)] if depuis else []
                bornes += [(maintenant() - timedelta(minutes=int(recent[1])), datetime.max)] if recent else []
                en_cours = "statusCategory" in jql
                sel = [t for t in sel if any(a <= datetime.fromisoformat(t["fields"]["updated"][:19]) < b for a, b in bornes)
                       or en_cours and t["fields"]["assignee"] and t["fields"]["status"]["name"] in ("In Progress", "In Review")]
            m = re.search(r"key in \(([^)]*)\)", jql)
            if m:
                cles = re.findall(r'"([^"]+)"', m[1])
                sel = [t for t in sel if t["key"] in cles]
            d, n = int(q["startAt"]), min(int(q["maxResults"]), 4)  # petites pages : exerce la pagination
            return self._rep(200, {"total": len(sel), "issues": sel[d:d + n]})
        self._rep(404, {"errorMessages": ["Introuvable dans la démonstration."]})


def classeur(lignes, onglet="Presences", modifie=None):
    """Fabrique un .xlsx minimal. Les dates sont écrites en numéros de série Excel."""
    def col(c):
        return (chr(64 + c // 26) if c >= 26 else "") + chr(65 + c % 26)
    xml = ""
    for l, ligne in enumerate(lignes, 1):
        xml += f'<row r="{l}">'
        for c, v in enumerate(ligne):
            ref = f"{col(c)}{l}"
            if isinstance(v, date):
                v = (v - date(1899, 12, 30)).days
            if isinstance(v, (int, float)):
                xml += f'<c r="{ref}"><v>{v}</v></c>'
            elif v:
                xml += f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
        xml += "</row>"
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    p = "http://schemas.openxmlformats.org/package/2006"
    mt = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", f'<Types xmlns="{p}/content-types"><Default Extension="rels" ContentType='
                   '"application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   f'<Override PartName="/xl/workbook.xml" ContentType="{mt}sheet.main+xml"/>'
                   f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{mt}worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{p}/relationships"><Relationship Id="rId1" Type="{r}/officeDocument" '
                   'Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="{r}"><sheets><sheet name="{escape(onglet)}" sheetId="1" r:id="rId1"/>'
                   "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{p}/relationships"><Relationship Id="rId1" '
                   f'Type="{r}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{xml}</sheetData></worksheet>")
        if modifie:
            z.writestr("docProps/core.xml", f'<cp:coreProperties xmlns:cp="{p}/metadata/core-properties" xmlns:dcterms='
                       f'"http://purl.org/dc/terms/"><dcterms:modified>{modifie}</dcterms:modified></cp:coreProperties>')
    return tampon.getvalue()


def grille_demo(lundi):
    """Alice absente le mercredi, Bruno absent une demi-journée le jeudi, Chloé absente de la grille."""
    jours = [lundi + timedelta(n) for n in range(-7, 21)]

    def ligne(nom, absences):
        return [nom, "Dev"] + ["" if d.weekday() > 4 else absences.get((d - lundi).days, 1) for d in jours]
    return [["Présences de démonstration"], ["Nom", "Rôle", *jours], ligne("MARTIN Alice", {2: "C"}), ligne("Petit Bruno", {3: 0.5})]


def servir(tickets, port=0):
    s = ThreadingHTTPServer(("127.0.0.1", port), type("F", (FauxJira,), {"tickets": tickets}))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_address[1]}"


def demarrer():
    # Semaine de référence : la dernière semaine complète.
    auj = maintenant().date()
    lundi = auj - timedelta(auj.weekday() + 7)
    s, url = servir([])
    s.RequestHandlerClass.tickets = jeu(lundi, url)
    f = Path(__file__).resolve().parent / "demo-rapports" / "conges-demo.xlsx"
    f.parent.mkdir(exist_ok=True)
    f.write_bytes(classeur(grille_demo(lundi), f"Equipe {lundi.year}", modifie=f"{lundi}T07:00:00Z"))
    return {"url": url, "jeton": JETON, "projet": "DEMO", "mois": lundi.month, "annee": lundi.year, "conges": str(f)}
