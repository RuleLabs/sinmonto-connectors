# Journal des modifications

*[English version](./CHANGELOG.md)*

Les changements notables des paquets de ce dépôt sont documentés dans ce
fichier. Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/),
et les paquets suivent le [versionnage sémantique](https://semver.org/lang/fr/)
(les versions `0.x.y` sont instables par convention). Les trois paquets
partagent leur numéro de version, et chaque version dépend de la version
mineure correspondante de [sinmonto](https://github.com/RuleLabs/sinmonto).
Le README de chaque paquet a une section « Passer de la 0.1 à la 0.2 ».

## [0.2.0] - non publiée

Les trois paquets passent à sinmonto 0.2 (`sinmonto>=0.2,<0.3`) : une
condition peut être inconnue, les valeurs sont exactes et typées (format 1),
les faits peuvent suivre un schéma, et les contextes écrits par une
évaluation sont enregistrés ensemble.

### sinmonto-sqlite
- **Modifié :** les valeurs sont écrites avec le codec public du cœur
  (format 1) ; le codec privé du paquet disparaît. Les fichiers écrits par
  la 0.1 s'ouvrent tels quels, sans étape de migration.
- **Ajouté :** `save_all()` écrit tous les contextes d'une évaluation dans
  une seule transaction : tous ou aucun, entre threads comme entre processus.
- **Ajouté :** `python -m sinmonto_sqlite verify CHEMIN` liste les lignes
  d'un fichier que la 0.2 ne peut pas relire (code de sortie 0, 1 ou 2).
- **Corrigé :** quand plusieurs processus ouvraient ensemble un même fichier
  neuf, le passage en WAL pouvait échouer aussitôt avec « database is
  locked » ; il attend désormais jusqu'à `busy_timeout`.

### sinmonto-mcp
- **Modifié :** un appel à l'outil `T` est un fait de type
  `mcp.tool_call/T`, vérifié par un schéma construit à partir du schéma
  d'entrée de l'outil ; des arguments qui ne le suivent pas sont refusés.
  Le garde applique et annonce les outils et schémas lus au démarrage.
- **Modifié :** une condition que la politique ne peut pas décider refuse
  l'appel, sauf pour une règle qui ne peut qu'autoriser.
- **Modifié :** les règles sont vérifiées au démarrage : une règle portée
  par un outil qu'aucun serveur n'expose, une règle qui ne peut jamais
  s'exécuter, ou une règle qui lit un champ absent de certains de ses faits
  est refusée. Nouvel utilitaire `exposed_tools()`.
- **Modifié :** chaque refus passe par l'événement de verdict ; les
  décisions d'une session sont linéarisables.
- **Modifié :** après une approbation humaine, l'appel est réévalué si la
  session a changé entre-temps, et un refus humain l'emporte toujours ; les
  approbations encore en attente à l'arrêt sont conclues comme abandonnées.
- **Modifié :** le journal d'audit est toujours chaîné par hachage et écrit
  sur disque par défaut ; un appel dont l'enregistrement ne peut pas être
  écrit est refusé ; les arguments qui dépassent les limites de valeurs du
  cœur sont omis de l'enregistrement. Nouvelle commande `verify-audit` et
  rétention par nombre et par âge.
- **Modifié :** les messages d'exception de la politique ne sont pas envoyés
  au client ; l'exemple `destructive_commands` demande une approbation par
  défaut.
- **Modifié :** un fichier de politique qui définit `FACT_SCHEMAS` ou
  `ENGINE_CONFIG` (déclarations destinées à sinmonto-cli) est refusé au
  démarrage.

### sinmonto-cli
- **Modifié :** les enregistrements passent en version 2 (`decision.v2`,
  `error.v2`, `check.v2`) : valeurs exactes en format 1, `contexts` (chaque
  contexte écrit par l'évaluation), `outcome` des règles, `truth` et
  `detail` des conditions, signaux d'une cascade, `has_unknowns` et
  `unknown_rules`. `trace_id` est déterministe ; `--omit-trace-id`
  disparaît.
- **Ajouté :** code de sortie 7 quand une règle n'a pas pu décider
  (inconnue) ; codes d'erreur `schema_violation`, `rule_error` et
  `runtime_error`.
- **Ajouté :** `--payloads format1` (toute valeur de l'univers sinmonto,
  exactement) et `--max-event-bytes` (1 Mio par défaut).
- **Ajouté :** un fichier de politique peut déclarer `FACT_SCHEMAS` et
  `ENGINE_CONFIG` ; `sinmonto check` montre les schémas, les portées, les
  déclarations, les valeurs de vérité possibles de chaque condition et
  l'empreinte du moteur.
- **Modifié :** l'entrée est du JSON UTF-8 strict : clés en double et
  nombres trop grands pour un float refusés ; la sortie texte échappe les
  caractères non imprimables.
- **Modifié :** l'horloge ne passe jamais derrière un contexte enregistré
  que le moteur charge, pour chaque entité d'une cascade.

## [0.1.0] - 2026-12-08

Première version de sinmonto-sqlite, sinmonto-mcp et sinmonto-cli, sur
sinmonto 0.1.
