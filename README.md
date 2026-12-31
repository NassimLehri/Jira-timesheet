# Rapport Timesheet Jira

Application locale qui montre à chacun sur quels tickets il était chaque semaine. Elle reprend l'agent « Rapport mensuel Timesheet » et la skill `live-rapport-timesheet` : elle lit Jira,
déduit les congés confirmés et crée ou complète les rapports mensuels HTML. Aucune IA n'intervient dans les calculs.

## Démarrer

Il faut Python 3.9 ou plus récent, sans autre installation, et un accès réseau à Jira (VPN si nécessaire).

- Windows : double-cliquer sur `lancer.bat`
- macOS ou Linux : `./lancer.command`
- Essai avec un Jira fictif : `python app.py --demo`

Le navigateur s'ouvre sur l'application, accessible uniquement depuis votre poste.

## Ma semaine

C'est l'écran d'accueil une fois Jira et le projet réglés. Il montre, jour par jour, les tickets du compte connecté, regroupés par Epic :

- barre pleine : le ticket était à votre nom **et** en cours dans Jira (catégorie de statut « en cours ») ;
- barre vide : il était à votre nom, mais à faire, en attente ou terminé.

Les Epics sont repliés, comme les personnes dans le rapport : un clic montre leurs tickets, un clic sur un ticket ses changements de statut.
Les flèches changent de semaine. « Copier ma semaine » copie un résumé en texte.
Un administrateur du projet dans Jira y choisit aussi une autre personne de l'équipe ; les autres ne voient que leur
semaine. La liste contient les personnes ayant des tickets récents dans le projet, celles dont les tickets ont été réattribués depuis et celles déjà vues,
mémorisées sur le poste de l'administrateur : elle reste disponible si Jira ne répond pas.
Les règles sont celles du rapport. Un ticket en cours y figure même sans changement depuis plus de 14 jours ; son détail le signale.
Rien n'est écrit : cet écran ne crée ni ne modifie aucun rapport. Il décrit l'état des tickets dans Jira, pas les heures travaillées.
L'écran se relit seul quand on y revient, après la génération d'un rapport, puis toutes les cinq minutes tant qu'il est visible ;
« Relire Jira » relit tout, tout de suite. Les relectures automatiques et les semaines plus anciennes ne demandent à Jira que ce qui manque. Si Jira ne répond pas, la dernière lecture reste affichée avec un avertissement.

## Réglages et rapport du mois

En haut des réglages, un bilan liste ce qui reste à compléter ou à vérifier ; chaque ligne mène au bon cadre. Tout est réglé quand l'onglet
affiche ✓.

L'onglet « Rapport du mois » n'est affiché qu'aux administrateurs du projet dans Jira.

1. **Connexion** : adresse de Jira et jeton d'accès personnel (Jira, votre profil, « Jetons d'accès personnels »).
2. **Projet**, puis onglet « Rapport du mois » pour la période : pour compléter des rapports existants, indiquez le dossier `Rapports` qui les contient déjà.
   Par défaut, les rapports sont dans `Documents\Timesheet Jira\Rapports`. Ceux d'une version antérieure, rangés dans le dossier de l'application, y sont
   copiés au lancement ; rien n'est effacé ni remplacé, et un fichier texte laissé dans l'ancien dossier l'indique.
   Par défaut, seuls les tickets du compte Jira connecté sont inclus ; « Toute l'équipe » les inclut tous.
   L'administrateur est le compte ayant la permission « Administrer les projets » sur ce projet dans Jira.
   Votre profil (administrateur ou non) est affiché et conservé pour chaque projet, avec la date de vérification. Le choix est mémorisé.
   Chaque portée a ses propres fichiers : un rapport personnel, dont le nom finit par celui de la personne, ne remplace jamais
   celui de l'équipe.
3. **Congés** : collez le lien SharePoint du classeur (ou choisissez un fichier du poste), sélectionnez les onglets.
   L'application cherche chaque personne Jira dans la grille et ne vous interroge que sur celles qu'elle ne retrouve pas.
4. **Personnes du rapport** (« Toute l'équipe » seulement) : décochez les personnes et comptes techniques à laisser de côté. Une date de
   départ se saisit dans la zone de texte dépliable. La liste vient des tickets récents ; un nom absent peut y être ajouté à la main.
5. **Semaines** : vérifiez ce qui sera ajouté, actualisé ou conservé, puis générez.

### Lire le classeur dans SharePoint

Les onglets sont choisis selon la période du rapport : « nom année » (par exemple « Equipe 2026 »), plus l'année précédente pour un
rapport de janvier et la suivante pour un rapport de décembre. Le nom est déduit du classeur ; s'il y en a plusieurs possibles, cochez
l'onglet une fois et il sera retenu sur votre poste. « Toujours les onglets cochés » remplace cette règle.
Le mois et l'année en cours sont proposés à chaque lancement.

La dernière lecture réussie est refaite à chaque lancement, avec la même légende. Un fichier choisi avec
« Choisir le classeur » fait exception : le navigateur ne donne pas son emplacement. Pour le relire seul, indiquez son chemin.

- **Lire dans SharePoint** (Windows avec Excel) : Excel ouvre le lien en arrière-plan, en lecture seule et macros désactivées,
  avec le compte Office connecté. Une copie temporaire est lue puis supprimée.
- **Passer par le navigateur** (tous systèmes) : le navigateur télécharge le fichier avec la session Microsoft et l'application le
  lit dès son arrivée dans Téléchargements. Cette copie y reste ; supprimez-la si besoin.

Un lien copié depuis la barre d'adresse (`Doc.aspx`) ne contient pas le dossier : l'application essaie les fichiers récents
d'Excel, puis la racine de la bibliothèque. En cas d'échec, elle passe seule par le navigateur et affiche la raison. Si le fichier est ailleurs, ouvrez « Excel ne trouve pas le fichier ? » et indiquez son dossier, qui sera mémorisé.

## Règles appliquées

| Sujet | Règle |
|---|---|
| Temps | Lundi à vendredi, 09:00 à 17:00, heure de Paris, hors jours fériés |
| Attribution | Reconstituée depuis l'historique, de la création à la résolution, réouvertures comprises |
| Fin de vie | Résolution renseignée, ou statut de la catégorie « Terminé » de Jira (ou nommé Approuvé, Done, Fermé, Terminé, Closed ou Canceled) |
| Sélection | En cours pendant la semaine (catégorie Jira), ou changé dans les 14 jours précédant son arrêt d'après l'historique ; un commentaire ne compte pas. Exclu si terminé depuis avant |
| Semaine | Appartient au mois de son lundi |
| Archivage | Une semaine est archivée s'il ne lui restait aucun temps ouvré à son arrêt ; sinon elle est provisoire et sera actualisée |
| Correction | Une semaine archivée n'est recalculée que si vous la cochez ; le rapport le mentionne, avec un motif facultatif |
| Demi-journée | Moitiés 09:00–13:00 et 13:00–17:00. Si la moitié absente change le résultat, une fourchette est affichée |
| Homonymes | Deux comptes Jira de même nom restent séparés, avec leur identifiant ; les absences de ce nom sont appliquées aux deux, avec un avertissement |
| Doute | Code inconnu, case vide, personne absente de la grille, historique incohérent : signalé, jamais deviné |

Avant d'écrire, l'application relit le rapport, le compare aux données calculées et vérifie que les archives sont identiques. En cas d'écart, rien n'est
écrit. La version précédente est copiée dans `sauvegardes/`.
Un rapport Markdown d'une version antérieure y est déplacé.

## Confidentialité

- Jira ne reçoit que des requêtes de lecture (GET) ; le classeur de congés n'est jamais modifié.
- Les réglages (adresse de Jira, projet, période, dossier, lien et onglets des congés, exclusions, noms rapprochés de la grille) sont mémorisés
  dans votre profil : `%APPDATA%\timesheet-jira\config.json` sous Windows. Ils survivent aux mises à jour de l'application.
- `config.json` est la mémoire interne de l'application (jeton chiffré, exclusions, noms de l'équipe déjà vus par un administrateur, choix faits dans la page). Il ne répète rien de ce qui
  est dans `reglages.ini`.
- `reglages.ini`, dans le même dossier, est fait pour être modifié à la main : connexion à Jira, projet, classeur de congés, onglet et codes,
  dossier des rapports. « Ouvrir le fichier de réglages » l'ouvre depuis la page, et `ouvrir-reglages.bat`
  d'un double-clic sous Windows. Seul ce qui y manque est demandé. Un jeton écrit dans ce
  fichier est chiffré par Windows puis retiré du fichier à la lecture suivante.
- Pour préparer l'application pour une équipe, placez un `reglages.ini` à côté de `app.py` (projet, onglet…). Au premier lancement, il
  remplit les champs encore vides, puis il est supprimé : il ne reste que celui du profil. N'y mettez pas de jeton.
- Le jeton n'est mémorisé que si « Me connecter automatiquement au lancement » est coché, et seulement sous Windows : il est chiffré par Windows
  et lisible uniquement depuis votre session. Le contenu du fichier de congés n'est jamais enregistré.
- Le profil conservé est réutilisé pendant 30 jours sans interroger Jira. « Revérifier mon profil » l'actualise tout de suite. Il est
  effacé si l'adresse de Jira ou le compte change.
- « Oublier mes informations » efface le tout, sans toucher aux rapports.
- L'application ne voit ni mot de passe ni jeton Microsoft : Excel ou le navigateur utilise la session de la personne.
- Les rapports contiennent des données par personne : ne les réutilisez pas pour évaluer une performance individuelle.

## Limites

- Le contrôle du droit d'administrateur est fait par l'application, sur le poste de la personne. Il ne remplace pas les droits
  Jira : quelqu'un qui peut consulter les tickets de l'équipe dans Jira le peut toujours, sans passer par l'application.
- Jira Data Center ou Server (API v2) uniquement, pas Jira Cloud.
- La colonne et la première ligne des noms se règlent (`colonne_nom = C`, `ligne_nom = 8`, par exemple). Vides, elles sont détectées.
- La grille doit contenir les jours en ligne ou en colonne, avec les noms en regard : dates complètes, ou numéros de jour sous les
  mois. Si elle n'est pas reconnue, l'application affiche le début de l'onglet, textes masqués.
- Un Epic situé dans un autre projet n'est pas lu ; seule sa clé est affichée.

## En cas de problème

- **Certificat non reconnu** : définissez la variable `JIRA_CA` avec le chemin du certificat racine de l'entreprise (`.pem`).
- **Redirection vers une page de connexion** : vérifiez le VPN et l'adresse exacte de Jira.

Tests : `python -m unittest discover tests`. Ils sont lancés sous Windows et Linux à chaque publication (onglet Actions du dépôt), avec un
Jira fictif. Les écrans sont essayés dans un vrai navigateur (Edge sous Windows) ; pour le faire sur votre
poste, installez d'abord Playwright (`python -m pip install playwright`), dont l'application elle-même n'a pas besoin.
Excel et SharePoint n'y sont pas disponibles : la lecture réelle du classeur par Excel n'est pas testée.
