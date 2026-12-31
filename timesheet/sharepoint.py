"""Lecture du classeur dans SharePoint avec la session Microsoft de la personne.

Voie 1 (Windows) : l'Excel du poste ouvre le lien en lecture seule, macros désactivées,
avec le compte Office déjà connecté, puis en remet une copie temporaire à l'application.
Voie 2 : le navigateur, déjà connecté, télécharge le fichier que l'application récupère.
Aucun mot de passe ni jeton Microsoft ne passe par l'application.
"""
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .conges import ErreurConges

# Bibliothèques essayées quand le lien ne contient pas le chemin réel.
BIBLIOTHEQUES = ("Documents partages", "Shared Documents")
EXTENSIONS = (".xlsx", ".xlsm")

# Aucun guillemet double : le script est transmis en argument. Les valeurs passent par l'environnement.
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }
$connus = @()
try { foreach ($b in [Runtime.InteropServices.Marshal]::GetActiveObject('Excel.Application').Workbooks) { $connus += $b.FullName } } catch { }
$avant = @(Get-Process -Name EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
try { $xl = New-Object -ComObject Excel.Application } catch { 'ABSENT:' + $_.Exception.Message; exit 2 }
$nouveaux = @(Get-Process -Name EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id } | Where-Object { $avant -notcontains $_ })
if ($nouveaux.Count -eq 1) { 'PID:' + $nouveaux[0] }
$ok = $false
try {
  $xl.DisplayAlerts = $false
  $xl.AutomationSecurity = 3
  $xl.EnableEvents = $false
  try { foreach ($f in $xl.RecentFiles) { $connus += $f.Path } } catch { }
  $liens = @()
  if ($env:TS_NOM) {
    foreach ($c in $connus) {
      $u = [Uri]::UnescapeDataString(([string]$c -split '\?')[0])
      if ($u.StartsWith($env:TS_SITE + '/', 'OrdinalIgnoreCase') -and (($u -split '/')[-1] -eq $env:TS_NOM)) { $liens += $u }
    }
  }
  $liens = @(@($liens) + @($env:TS_LIENS -split '\|') | Select-Object -Unique)
  foreach ($lien in $liens) {
    $wb = $null
    try {
      $wb = $xl.Workbooks.Open($lien, 0, $true)
      if ($env:TS_NOM -and ($lien -ne $env:TS_ORIGINE) -and ($wb.Name -ne $env:TS_NOM)) { throw ('Autre document obtenu : ' + $wb.Name) }
      $wb.SaveCopyAs($env:TS_COPIE)
      'OK:' + $wb.FullName
      $ok = $true
    } catch { 'ECHEC:' + $lien + ' : ' + ($_.Exception.Message -replace '\s+', ' ') }
    finally { if ($wb) { try { $wb.Close($false) } catch { } } }
    if ($ok) { break }
  }
} finally {
  try { $xl.Quit() } catch { }
  try { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($xl) } catch { }
}
if (-not $ok) { exit 3 }
"""


class Lien:
    """Analyse un lien SharePoint : page Doc.aspx, lien de partage ou chemin direct."""

    def __init__(self, url, dossier=""):
        self.url = url.strip().strip('"')
        u = urlsplit(self.url)
        hote = (u.hostname or "").lower()
        if u.scheme != "https" or not hote.endswith(".sharepoint.com") or u.username or "|" in self.url:
            raise ErreurConges("Lien SharePoint attendu, de la forme https://….sharepoint.com/…")
        racine, chemin = f"https://{hote}", unquote(u.path)
        q = {k.lower(): v[0] for k, v in parse_qs(u.query).items()}
        self.nom, self.candidats, self.site = "", [], racine
        site, page, _ = chemin.partition("/_layouts/")
        guid = re.fullmatch(r"\{?([0-9a-fA-F-]{36})\}?", q.get("sourcedoc", ""))
        if page and guid:
            self.site = racine + site
            self.nom = q.get("file", "")
            if self.nom:
                self._verifier_nom()
                dossier = dossier.strip().replace("\\", "/").strip("/")
                if re.search(r'[|"<>:*?]|(^|/)\.\.(/|$)', dossier):
                    raise ErreurConges("Nom de dossier SharePoint invalide.")
                if dossier.split("/")[0] in BIBLIOTHEQUES:
                    dossiers = [dossier]
                else:
                    dossiers = [f"{b}/{dossier}" for b in BIBLIOTHEQUES] if dossier else []
                self.candidats = [f"{racine}{site}/{d}/{self.nom}" for d in dict.fromkeys([*dossiers, *BIBLIOTHEQUES])]
            self.candidats.append(self.url)
            self.telechargement = f"{racine}{quote(site)}/_layouts/15/download.aspx?UniqueId={guid[1]}"
            return
        direct = re.sub(r"^/:x:/r(?=/)", "", chemin)  # lien « :x:/r » : le chemin réel y figure
        if direct.lower().endswith(EXTENSIONS):
            self.nom = direct.rsplit("/", 1)[1]
            self.candidats = [racine + direct]
            self.telechargement = f"{racine}{quote(direct)}?download=1"
        elif re.match(r"/:x:/", chemin):
            self.candidats = [self.url]
            self.telechargement = f"{racine}{u.path}?" + (u.query + "&" if u.query else "") + "download=1"
        else:
            raise ErreurConges("Ce lien ne désigne pas un classeur Excel. Ouvrez le fichier dans SharePoint et copiez son adresse.")

    def _verifier_nom(self):
        if not self.nom.lower().endswith(EXTENSIONS) or re.search(r'[\\/|"<>:*?]', self.nom):
            raise ErreurConges("Le lien ne désigne pas un classeur .xlsx ou .xlsm.")


def excel_possible():
    return sys.platform == "win32"


def lire_par_excel(url, dossier="", delai=150, lancer=None):
    """Renvoie (octets, nom, adresse ouverte). dossier : emplacement dans la bibliothèque, si le lien ne le donne pas."""
    lien = Lien(url, dossier)
    if not (lancer or excel_possible()):
        raise ErreurConges("La lecture directe par Excel n'existe que sous Windows. Utilisez « Passer par le navigateur ».")
    with tempfile.TemporaryDirectory(prefix="timesheet-", ignore_cleanup_errors=True) if sys.version_info >= (3, 10) \
            else tempfile.TemporaryDirectory(prefix="timesheet-") as temporaire:
        copie = Path(temporaire) / ("copie" + (Path(lien.nom).suffix or ".xlsm"))
        env = {**os.environ, "TS_LIENS": "|".join(lien.candidats), "TS_NOM": lien.nom, "TS_COPIE": str(copie),
               "TS_SITE": lien.site, "TS_ORIGINE": lien.url}
        sortie = (lancer or _powershell)(env, delai)
        ouvert = next((l[3:] for l in sortie if l.startswith("OK:")), None)
        if ouvert and copie.is_file():
            donnees = copie.read_bytes()
            if donnees[:4] == b"\xd0\xcf\x11\xe0":
                raise ErreurConges("Excel a ouvert le classeur, mais sa copie est chiffrée (étiquette de confidentialité ou mot de "
                                   "passe) : l'application ne peut pas la lire.")
            if donnees[:2] != b"PK":
                raise ErreurConges(f"Excel a obtenu autre chose que le classeur en ouvrant {ouvert}.")
            return donnees, lien.nom or unquote(ouvert).rsplit("/", 1)[-1], ouvert
    detail = "".join(f"\n- {l[6:]}" for l in sortie if l.startswith("ECHEC:"))
    absent = next((l[7:] for l in sortie if l.startswith("ABSENT:")), None)
    if absent is not None:
        raise ErreurConges(f"Excel n'a pas pu être démarré sur ce poste : {absent}")
    if "DELAI" in sortie:
        raise ErreurConges("Excel n'a pas répondu à temps : une fenêtre de connexion Microsoft attend peut-être." + detail)
    if not detail:
        raise ErreurConges("PowerShell n'a rien renvoyé : il est probablement restreint sur ce poste.")
    raise ErreurConges("Excel n'a pas pu ouvrir le classeur. Adresses essayées :" + detail)


def _powershell(env, delai):
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        p = subprocess.Popen([str(exe), "-NoProfile", "-NonInteractive", "-Command", SCRIPT], env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        raise ErreurConges("PowerShell est bloqué sur ce poste.")
    fini = True
    try:
        brut, _ = p.communicate(timeout=delai)
    except subprocess.TimeoutExpired:
        fini = False
        p.kill()
        brut, _ = p.communicate()
    lignes = brut.decode("utf-8", "replace").splitlines()
    if not fini:
        # Ne fermer que l'Excel lancé ici, jamais celui de la personne.
        pid = next((l[4:] for l in lignes if l.startswith("PID:")), "")
        if pid.isdigit():
            subprocess.run(["taskkill", "/F", "/PID", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lignes.append("DELAI")
    return lignes


def dossier_windows(valeur, defaut):
    """Dossier personnel, à son emplacement réel s'il a été déplacé (OneDrive, autre disque)."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, valeur)[0]))
        except OSError:
            pass
    return Path.home() / defaut


def dossier_telechargements():
    return dossier_windows("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads")


def dossier_documents():
    return dossier_windows("Personal", "Documents")


def lire_par_navigateur(url, delai=120, dossier=None, ouvrir=webbrowser.open, pas=0.5):
    """Ouvre le téléchargement dans le navigateur et attend le nouveau fichier. Renvoie (octets, nom, chemin)."""
    lien, dossier = Lien(url), Path(dossier or dossier_telechargements())
    if not dossier.is_dir():
        raise ErreurConges(f"Dossier de téléchargement introuvable : {dossier}. Choisissez le fichier à la main.")

    def nfc(t):
        return unicodedata.normalize("NFC", t).lower()
    tige = nfc(Path(lien.nom).stem)

    def etat():
        res = {}
        for f in dossier.iterdir():
            # Le navigateur ajoute « (1) » si le fichier existe déjà.
            if f.suffix.lower() in EXTENSIONS and not f.name.startswith("~$") and \
                    (not tige or re.fullmatch(re.escape(tige) + r"( ?\(\d+\))?", nfc(f.stem))):
                try:
                    s = f.stat()
                    res[f] = (s.st_mtime_ns, s.st_size)
                except OSError:
                    pass
        return res
    avant, precedent, limite = etat(), {}, time.monotonic() + delai
    ouvrir(lien.telechargement)
    while time.monotonic() < limite:
        time.sleep(pas)
        nouveaux = {f: e for f, e in etat().items() if avant.get(f) != e and e[1]}
        if len(nouveaux) > 1:
            raise ErreurConges("Plusieurs classeurs viennent d'être téléchargés : choisissez le bon à la main.")
        if nouveaux and nouveaux == precedent:  # taille stable
            f = next(iter(nouveaux))
            return f.read_bytes(), lien.nom or f.name, str(f)
        precedent = nouveaux
    raise ErreurConges(f"Aucun nouveau fichier reçu dans {dossier}. Connectez-vous à SharePoint dans le navigateur qui vient de "
                       "s'ouvrir puis réessayez, ou choisissez le fichier à la main.")
