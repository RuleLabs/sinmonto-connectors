# sinmonto-mcp

*[English version](./README.md)*

Un garde de politique pour les appels d'outils des agents IA sur le Model
Context Protocol (MCP), construit sur le moteur de décision
[sinmonto](https://github.com/RuleLabs/sinmonto). **La règle décide, le garde
exécute.**

```text
client MCP   <--stdio-->  sinmonto-mcp  <--stdio-->  serveur(s) MCP amont
(hôte agent)              politique + audit          (fichiers, shell, HTTP...)
```

Le garde expose les outils d'un ou plusieurs serveurs MCP amont. Chaque
`tools/call` devient un `Fact` et un `Signal` sinmonto, typés par le schéma
d'entrée que le serveur amont a publié ; votre politique, un fichier Python de
règles sinmonto, renvoie des effets `ALLOW`, `DENY` ou `REQUIRE_APPROVAL` ; le
garde transmet l'appel, le refuse avec une explication tirée de la trace de
décision, ou demande à un humain. Chaque décision est écrite dans un journal
d'audit chaîné par hachage, avec sa trace complète.

État : 0.2.0, alpha. Python 3.11+. Dépend de `sinmonto` 0.2 et du SDK Python
officiel de MCP (`mcp>=2.1.0,<3`). Transport : stdio.

**Lisez d'abord le [modèle de menace](#modèle-de-menace) : c'est une couche
de politique, pas un bac à sable.**

## Installation

```bash
pip install sinmonto-mcp            # état de session en mémoire
pip install "sinmonto-mcp[sqlite]"  # état de session qui survit aux redémarrages
```

## Mise en place en cinq minutes

**1. Écrivez une politique** (`policy.py`). C'est du Python ordinaire : une
fonction `register` qui ajoute des règles sinmonto au moteur que le garde lui
donne. Chaque règle dit à quels outils elle s'applique (`on=calls(...)`).

```python
import os

from sinmonto_mcp import allow_rule, approval_rule, calls, deny_rule


def inside(path, root):
    """True if path stays inside root once '..' and symbolic links are resolved."""
    target = os.path.realpath(os.path.join(root, path))
    return os.path.commonpath([root, target]) == root


def register(engine, settings):
    workdir = os.path.realpath(settings["workdir"])

    @allow_rule(on=calls("read_text_file", "list_directory"), engine=engine)
    def read_only(ctx, fact):
        return "read-only tool"

    @allow_rule(on=calls("write_file", "edit_file"), engine=engine)
    def writes(ctx, fact):
        return "file write"

    @deny_rule(on=calls("write_file", "edit_file"), engine=engine)
    def writes_outside_workdir(ctx, fact):
        if not inside(fact.payload["arg.path"], workdir):
            return f"writing outside {workdir} is not allowed"
        return None

    @approval_rule(on=calls("move_file"), engine=engine)
    def moves(ctx, fact):
        return "moving files needs a human"
```

Un `DENY` l'emporte sur un `ALLOW` : `writes` autorise toutes les écritures
et `writes_outside_workdir` refuse celles qui sortent du répertoire de
travail. Ce qu'aucune règle ne décide tombe sur le verdict par défaut,
`DENY` sauf configuration contraire. Une version complète de cette politique
(`~`, arguments de tout type, `move_file`) :
[`examples/policies/workdir_writes.py`](examples/policies/workdir_writes.py).

**2. Écrivez la configuration** (`guard.toml`), à côté de la politique :

```toml
[policy]
path = "policy.py"

[policy.settings]
workdir = "/home/me/project"

[audit]
path = "audit.jsonl"

[[upstream]]
name = "filesystem"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/home/me/project"]
cwd = "/home/me/project"
```

Un exemple commenté avec toutes les options :
[`examples/guard.toml`](examples/guard.toml).

**3. Vérifiez-la.** Cette commande démarre les serveurs amont, compile la
politique contre les outils qu'ils exposent, liste ces outils et les règles
qui peuvent être indécidables, puis s'arrête :

```bash
sinmonto-mcp --config /home/me/guard/guard.toml --check
```

Une règle limitée à un outil qu'aucun serveur n'expose arrête le garde ici,
avec les noms qu'il connaît : une faute de frappe ne peut pas désactiver une
règle en silence.

**4. Faites pointer votre client MCP vers le garde** au lieu du serveur amont.

*Claude Code :*

```bash
claude mcp add guarded-filesystem -- sinmonto-mcp --config /home/me/guard/guard.toml
claude mcp list   # doit indiquer le serveur comme connecté
```

*Claude Desktop* (`claude_desktop_config.json`) :

```json
{
  "mcpServers": {
    "guarded-filesystem": {
      "command": "sinmonto-mcp",
      "args": ["--config", "/home/me/guard/guard.toml"]
    }
  }
}
```

*Tout autre client MCP* (Cursor, votre propre agent...) : déclarez un serveur
stdio dont la commande est `sinmonto-mcp` avec les arguments
`--config /chemin/absolu/guard.toml`. Utilisez des chemins absolus : les
clients démarrent les serveurs depuis un répertoire que vous ne choisissez
pas. Si le client ne trouve pas `sinmonto-mcp`, donnez le chemin complet de
l'exécutable (par exemple celui du `bin/` de votre environnement virtuel).

*Avec uv, sans installer d'abord :* utilisez `uvx` comme commande et
`["sinmonto-mcp", "--config", "/chemin/absolu/guard.toml"]` comme arguments
(`uvx --from "sinmonto-mcp[sqlite]" sinmonto-mcp ...` pour l'état de session
SQLite). uv télécharge le garde et ses dépendances dans un environnement en
cache au premier démarrage.

Ce qui a été testé : le garde avec un client scripté du SDK MCP officiel, sur
stdio, dans les deux époques du protocole (voir [Tests](#tests)) ; et Claude
Code CLI 2.1.346, où `claude mcp add` puis `claude mcp list` indique le garde
comme connecté. Les extraits pour Claude Desktop et Cursor suivent le format
de configuration documenté par ces clients ; ils n'ont pas été exécutés dans
ces tests.

## Écrire une politique

### Les faits que voient vos règles

Un appel à l'outil `t` est un fait de type `calls("t")` (le texte
`"mcp.tool_call/t"`), envoyé avec un signal de type `TOOL_CALL`. Son contenu :

| Champ | Valeur |
|---|---|
| `tool` | nom de l'outil tel que le client le voit (avec le `prefix` du serveur amont, s'il y en a un) |
| `upstream` | nom du serveur amont dans la configuration |
| `upstream_tool` | nom de l'outil sur le serveur amont |
| `arguments` | les arguments de l'appel (un dictionnaire) |
| `arg.<nom>` | chaque argument de premier niveau, aussi comme champ à part |
| `session` | le `[session] entity_id` configuré |
| `client` | le nom déclaré par le client MCP, ou `None` |

`Field()` lit le premier niveau du contenu : écrivez `Field("arg.amount")`
plutôt que de regarder dans `arguments` quand c'est possible. La condition
est alors vérifiée à la compilation de la politique, et elle apparaît dans la
trace et dans le message de refus. Les actions des règles peuvent lire tout
`fact.payload`.

### Les arguments sont typés avant toute règle

Au démarrage, le garde lit le schéma d'entrée que chaque serveur amont publie
pour chaque outil, et en fait un schéma de fait sinmonto :

- chaque propriété `p` devient le champ `arg.p`, avec le type que donne son
  `type` JSON Schema (`string`, `number`, `integer`, `boolean`, `null`,
  `array`, `object`, ou une liste de ces types ; les valeurs de `enum` et de
  `const` sont vérifiées aussi). Une propriété sans `type` accepte toute
  valeur ;
- une propriété listée dans `required` doit être présente ;
- un argument que le schéma ne déclare pas est refusé, sauf si le schéma le
  permet (`additionalProperties` vrai ou un schéma, `patternProperties`). Le
  schéma que le garde montre au client indique `additionalProperties: false`
  quand celui du serveur amont ne disait rien : un agent correct n'envoie pas
  ces arguments.

Un appel dont les arguments ne respectent pas le schéma est refusé avant
toute règle, avec un message qui nomme l'argument. Conséquence pour vos
règles : avec `"amount": {"type": "number"}` dans le schéma,
`Field("arg.amount") > 1000` ne rencontre jamais `"5000"` en texte, `null`,
un booléen ou `NaN` : ces appels sont refusés, jamais comparés.

Le garde vérifie les types, pas tous les mots-clés de JSON Schema : formats,
motifs, longueurs et bornes restent à vérifier par le serveur amont, et par
vos règles.

### Portées

Chaque règle dit à quels faits elle s'applique, et le garde vérifie au
démarrage qu'elle peut s'exécuter et lire ses champs :

- `on=calls("write_file", "edit_file")` : les appels à ces outils. Le cœur
  vérifie les conditions contre les schémas de fait de ces outils à la
  compilation (un champ qui n'existe pas, ou une condition qui ne peut jamais
  être vraie ou jamais fausse, est une erreur) ;
- `on_signal=TOOL_CALL` : tous les appels d'outils. Ses conditions ne
  peuvent lire que les champs de tout appel (`tool`, `upstream`,
  `upstream_tool`, `arguments`, `session`, `client`) ;
- `on=VERDICT` : les événements de verdict (voir
  [État de session](#état-de-session)).

Le garde refuse de démarrer si une règle est limitée à un outil qu'aucun
serveur n'expose, à un type qu'il ne produit jamais, si ses `on=` et
`on_signal=` ne sélectionnent rien, ou si elle lit un champ que certains des
faits qu'elle voit n'ont pas : une telle règle ne s'exécuterait jamais, ou
serait indécidable sur ces faits.

Une politique écrite pour plusieurs serveurs possibles peut croiser ses noms
d'outils avec ceux qui sont exposés : `exposed_tools(engine)` les renvoie,
donc `on=calls(sorted(READ_ONLY & exposed_tools(engine)))` garde les noms
que le serveur possède (sautez la règle quand l'intersection est vide).

### Verdicts

Pour une règle à un seul verdict, utilisez un décorateur : `@allow_rule`,
`@deny_rule` ou `@approval_rule` prennent les arguments du `@rule` de
sinmonto (`on`, `on_signal`, `condition`, `priority`, `engine`...) ; la
fonction renvoie la raison (une chaîne) pour émettre le verdict, ou `None`
pour ne rien émettre. Le décorateur déclare ce que la règle peut faire
(`emits` son verdict, `writes=()`, `derives=False`, sauf si vous les donnez).

Pour une règle à plusieurs verdicts, utilisez le `@rule` de sinmonto avec les
fonctions d'effet `allow(rule_id, reason)`, `deny(rule_id, reason)` et
`require_approval(rule_id, reason)`, et déclarez `emits=(ALLOW, DENY, ...)`.

Quand plusieurs règles se déclenchent, le verdict le plus fort l'emporte :
**`DENY` > `REQUIRE_APPROVAL` > `ALLOW`**. Les autres types d'effets sont
écrits dans le journal d'audit et ne changent pas le verdict.

### Conditions indécidables

Les conditions sinmonto ont trois valeurs : TRUE, FALSE et UNKNOWN. Une
condition vaut UNKNOWN quand elle ne peut pas être tranchée : un argument
facultatif est absent, ou deux valeurs ne sont pas comparables (un texte et
un nombre, dans un argument que le schéma ne type pas ; `NaN`). Le garde
refuse un appel quand l'une de ses règles vaut UNKNOWN, avec un message qui
nomme la condition et la raison, sauf pour une règle déclarée comme ne
pouvant qu'autoriser (`@allow_rule` sans `writes` ni `derives`) : elle est
alors traitée comme non déclenchée, puisqu'elle n'aurait pu qu'ajouter une
autorisation.

Pour lire un argument facultatif, dites ce que signifie son absence :
`Field("arg.recursive").exists() & (Field("arg.recursive") == True)` vaut
FALSE quand l'argument est absent. `--check` liste les règles qui peuvent
valoir UNKNOWN.

### Quand le garde refuse

Le garde échoue fermé : l'appel est refusé quand

- aucune règle ne donne de verdict et `default_verdict` vaut `deny` (par
  défaut) ;
- une règle lève une exception, ou un signal dérivé dépasse la profondeur du
  moteur, même si une autre règle a autorisé l'appel ;
- une règle qui pourrait faire plus qu'autoriser vaut UNKNOWN ;
- les arguments ne respectent pas le schéma d'entrée de l'outil, ou dépassent
  une [limite](#limites) ;
- l'outil n'est exposé par aucun serveur amont ;
- le moteur lève une exception (y compris `StaleContextError` quand deux
  gardes partagent un fichier d'état et une session ; il n'y a pas de
  nouvelle tentative automatique) ;
- l'événement de verdict échoue (voir [État de session](#état-de-session)) ;
- la ligne d'audit ne peut pas être écrite.

Si la politique ne peut pas être chargée ou compilée, ou si la configuration
est invalide, le garde ne démarre pas (code de sortie 1 ou 2, message sur
stderr, et une ligne `startup_failed` dans le journal d'audit quand elle peut
être écrite).

Un refus arrive au client comme un résultat d'outil avec `isError: true` et
un texte comme :

```text
sinmonto-mcp denied the call to tool 'write_file':
- writes_outside_workdir: writing outside /home/me/project is not allowed
```

Le client voit les raisons écrites par vos règles et les conditions qui se
sont vérifiées. Quand une règle lève une exception, il n'en voit que le
type : son message peut citer les arguments ou les réglages de la politique,
et il va dans le journal d'audit.

### État de session

Le garde garde un contexte sinmonto par session (`[session] entity_id`).
Après chaque décision, il soumet le verdict final à votre politique : un
fait et un signal de type `VERDICT` (`"mcp.verdict"`), avec les champs
`verdict` (`ALLOW` ou `DENY`), `source` (`rule`, `default`, `error`,
`unknown`, `schema`, `limit`, `guard` ou `approval`), `called_tool`,
`called_upstream` et `call_id`. Chaque refus y arrive, quelle que soit sa
cause. Les règles limitées par `on=VERDICT` peuvent y répondre par des
modifications du contexte, par exemple pour compter les refus et suspendre
la session ; voir
[`examples/policies/suspend_after_denials.py`](examples/policies/suspend_after_denials.py).

Un événement de verdict qui échoue (une règle lève une exception), ou dans
lequel une règle qui pourrait changer l'état vaut UNKNOWN, refuse l'appel :
l'état serait faux sinon. Déclarez `writes=()` et `derives=False` sur une
règle qui ne fait que lire.

**Les appels simultanés sont décidés l'un après l'autre.** L'évaluation d'un
appel et l'événement de verdict qui enregistre son issue se font sous un même
verrou : chaque appel voit l'état laissé par les appels décidés avant lui.
Si une politique autorise 7 paiements par session et que 40 arrivent en même
temps, exactement 7 passent. Un appel qui attend l'approbation d'un humain
libère le verrou pendant que l'humain répond ; si l'état a changé entre-temps,
l'appel est décidé à nouveau avant que la réponse ne s'applique. Un refus
humain l'emporte toujours.

Avec `[state] backend = "memory"` (par défaut), l'état vit aussi longtemps
que le processus du garde. Avec `backend = "sqlite"`, il est gardé dans un
fichier par `sinmonto-sqlite` et survit aux redémarrages.

La politique est compilée une fois au démarrage : la changer demande de
redémarrer le garde. La table de configuration `[policy.settings]` est passée
à `register(engine, settings)` (en copie privée) : un même fichier de
politique peut servir plusieurs installations.

Le garde construit lui-même le moteur : un fichier de politique qui définit
`FACT_SCHEMAS` ou `ENGINE_CONFIG` (des déclarations que lit `sinmonto-cli`)
est refusé au démarrage au lieu d'être ignoré. Les schémas de faits
viennent des schémas d'entrée des outils des serveurs.

### Politiques d'exemple

Dans [`examples/policies/`](examples/policies/), chacune testée :

- `workdir_writes.py` : écritures de fichiers seulement dans un répertoire de
  travail (`..`, `~` et liens symboliques résolus ; arguments de tout type
  vérifiés) ;
- `destructive_commands.py` : refuse ou soumet à approbation les commandes
  shell destructrices (`rm -rf /`, `git push --force`, `DROP TABLE`,
  `terraform destroy`...) ; toute autre commande demande une approbation,
  sauf choix contraire. La recherche de motifs est une heuristique, pas un
  bac à sable ;
- `outbound_data.py` : les outils réseau ne peuvent joindre que les hôtes
  autorisés ; les URL que deux analyseurs pourraient lire différemment sont
  refusées ;
- `suspend_after_denials.py` : suspend une session après N refus.

## Les outils amont

Le garde lit les outils de chaque serveur amont une fois, au démarrage, et
applique ce qu'il a lu : la liste des outils et leurs schémas d'entrée. Un
serveur qui change ses outils pendant que le garde tourne
(`tools/list_changed`) n'est pas suivi : un nouvel outil n'est pas exposé, et
un nouvel argument est refusé comme non déclaré, jusqu'au redémarrage du
garde. Redémarrez le garde après avoir mis à jour un serveur amont : la
politique est alors compilée contre les nouveaux schémas, et une règle qui ne
convient plus arrête le garde au démarrage au lieu d'échouer sur un appel.

## Limites

Avant toute règle, les arguments d'un appel sont mesurés :

- `[limits] max_argument_bytes` (par défaut 1 048 576) : taille des
  arguments en JSON UTF-8 compact ;
- `[limits] max_argument_nodes` (par défaut 10 000) : nombre de valeurs JSON
  (objets, tableaux et scalaires) ;
- les bornes des valeurs sinmonto : au plus 99 niveaux d'objets et de
  tableaux imbriqués, en comptant l'objet des arguments, et des entiers d'au
  plus 2 000 bits.

Un appel qui dépasse une limite est refusé et enregistré sans ses arguments
(la ligne d'audit serait sinon aussi grosse qu'eux).

## Approbation humaine

`REQUIRE_APPROVAL` utilise l'élicitation MCP (mode formulaire) : l'utilisateur
voit l'outil, le serveur, les raisons de la politique et les arguments, et
répond oui ou non. Seul un `approve: true` explicite laisse passer l'appel,
une fois. Refuser, annuler, une réponse mal formée ou l'absence de réponse
dans le délai `[approval] timeout_seconds` (120 par défaut) refuse l'appel.

- Les clients sur la poignée de main initialize (protocole jusqu'à
  2025-11-25) reçoivent une requête `elicitation/create`.
- Les clients sur le protocole 2026-07-28 reçoivent un résultat
  `input_required` et rejouent l'appel avec la réponse. L'état de requête est
  un jeton aléatoire ; la décision en attente reste dans le garde, liée à cet
  outil et à ces arguments exacts, utilisable une fois, jusqu'au délai. Un
  jeton forgé ou rejoué est refusé ; une nouvelle tentative avec d'autres
  arguments est refusée, et l'appel qui avait demandé l'approbation aussi.
- Un client qui n'a pas déclaré la capacité d'élicitation reçoit un refus
  qui le dit.
- Une approbation encore en attente quand le garde s'arrête est conclue
  comme non approuvée : chaque appel reçoit sa ligne d'audit finale.

La prise en charge de l'élicitation dépend de chaque client ; ce garde a été
testé avec le client scripté du SDK dans les deux époques.

## Journal d'audit

`[audit] path` est obligatoire. Chaque décision est une ligne JSON : heure,
session, client, outil, serveur amont, verdict final, verdict et source de la
politique, raisons, effets, issue de l'approbation (avec les raisons pour
lesquelles elle a été demandée), la trace complète de la décision (chaque
condition, vraie, fausse ou inconnue) et la trace de l'événement de verdict.
Les demandes d'approbation du protocole 2026-07-28 ajoutent une ligne
`approval_requested`.

**Chaîne de hachage.** Chaque ligne porte `prev`, le SHA-256 de la ligne
précédente (64 zéros pour la première ligne d'un journal), et le garde
horodate chaque ligne avec son horloge (`time`, et `timestamp` en secondes
exactes), sans jamais revenir en arrière. Vérifiez un journal avec :

```bash
sinmonto-mcp verify-audit /home/me/guard/audit.jsonl
```

La commande lit l'archive puis le fichier courant, signale chaque maillon
rompu, et affiche l'empreinte de la dernière ligne (`head`). Code de sortie :
0 si la chaîne est intacte, 1 sinon, 2 s'il n'y a pas de journal. La chaîne
détecte une ligne modifiée, supprimée, insérée ou déplacée ; elle ne détecte
pas un journal réécrit en entier par quelqu'un qui peut écrire le fichier :
copiez l'empreinte `head` ailleurs (un ticket, une autre machine) pour le
détecter. Quand la politique de rétention retire les lignes les plus
anciennes, la chaîne restante reste intacte, et `verify-audit` affiche
l'empreinte dont elle part. Une ligne coupée par un plantage est terminée au
redémarrage du garde, signalée par `verify-audit`, et la chaîne continue
après elle.

**Durabilité.** Avec `[audit] fsync = "always"` (par défaut), chaque ligne
est sur le disque avant que l'appel ne continue. `"never"` laisse faire le
système d'exploitation : plus rapide, mais les dernières lignes peuvent être
perdues lors d'une coupure de courant.

**Masquage.** Avec `redact_arguments = true` (par défaut), les valeurs des
arguments sont remplacées par `"<redacted>"` dans le champ `arguments` et
dans les traces (les valeurs lues pour les conditions sur `arg.*` et
`arguments`), ainsi que le message d'une exception levée par une règle (son
type est gardé). Le texte que vos règles écrivent elles-mêmes (raisons,
contenus d'effets) est enregistré tel quel : n'y mettez pas de valeurs
secrètes des arguments. Avec `redact_arguments = false`, le journal peut
contenir des secrets passés en arguments.

**Rétention.** Le fichier est créé avec les permissions `0600`. Sa taille est
bornée par le nombre et l'âge des enregistrements :

- **nombre** : quand `audit.jsonl` contient `max_records` enregistrements
  (10 000 par défaut), il devient `audit.jsonl.1`, en remplaçant l'archive
  précédente, et un nouveau fichier commence. Au plus `2 × max_records`
  enregistrements sont sur le disque ;
- **âge** : les enregistrements plus vieux que `max_age_days` (30 par
  défaut) sont retirés des deux fichiers ; les âges sont calculés exactement,
  sur les horodatages. Le balayage a lieu à la première écriture après le
  démarrage, puis au plus toutes les heures (ou tous les dixièmes de
  `max_age_days` si c'est plus court), lors d'une écriture : un
  enregistrement expiré peut rester jusqu'à ce délai après son expiration, et
  tant que le garde est arrêté.

Les décisions plus anciennes sont supprimées : pour les garder plus
longtemps, copiez les fichiers ailleurs avant leur rotation. Utilisez un seul
processus de garde par fichier d'audit.

## Référence de configuration

| Clé | Par défaut | Signification |
|---|---|---|
| `[policy] path` | obligatoire | fichier de politique |
| `[policy] default_verdict` | `"deny"` | verdict quand aucune règle ne décide : `deny`, `allow`, `require_approval` |
| `[policy.settings]` | `{}` | passé à `register(engine, settings)` |
| `[session] entity_id` | `"default"` | entité de l'état de session |
| `[state] backend` | `"memory"` | `memory` ou `sqlite` |
| `[state] path` | | fichier d'état, obligatoire avec `sqlite` |
| `[state] namespace` | `""` | espace de noms sinmonto-sqlite |
| `[audit] path` | obligatoire | journal d'audit (JSON Lines, chaîné par hachage) |
| `[audit] redact_arguments` | `true` | masquer les valeurs des arguments dans le journal |
| `[audit] max_records` | `10000` | enregistrements par fichier avant rotation (une archive gardée) |
| `[audit] max_age_days` | `30` | les enregistrements plus vieux sont retirés |
| `[audit] fsync` | `"always"` | `always` : chaque ligne sur le disque avant que l'appel ne continue ; `never` |
| `[limits] max_argument_bytes` | `1048576` | taille des arguments d'un appel, en JSON |
| `[limits] max_argument_nodes` | `10000` | valeurs JSON dans les arguments d'un appel |
| `[approval] timeout_seconds` | `120` | attente d'une réponse humaine (finie, > 0) |
| `[[upstream]] name` | obligatoire | `[A-Za-z0-9_-]`, unique |
| `[[upstream]] command`, `args` | obligatoire, `[]` | comment démarrer le serveur (stdio) |
| `[[upstream]] env` | `{}` | variables ajoutées à un environnement minimal (`PATH`, `HOME`...) |
| `[[upstream]] cwd` | | répertoire de travail du serveur |
| `[[upstream]] prefix` | `""` | préfixe des noms d'outils exposés |

Les clés inconnues sont des erreurs. Les chemins relatifs sont résolus par
rapport au répertoire du fichier de configuration. Deux serveurs amont qui
exposent le même nom d'outil sans préfixes distincts arrêtent le garde au
démarrage.

## Modèle de menace

- **Une couche de politique, pas un bac à sable.** Un appel autorisé
  s'exécute avec tous les droits du serveur amont. Faites tourner les
  serveurs amont avec le minimum de privilèges nécessaire.
- **Le garde ne voit que ce qui passe par lui.** Un agent qui a un autre
  moyen d'agir (un shell, un autre serveur MCP, les outils intégrés du
  client) n'est pas contrôlé par ce garde.
- **Les descriptions d'outils des serveurs amont ne sont pas fiables.** Elles
  sont relayées au client telles quelles, jamais interprétées par le garde et
  jamais recopiées dans les messages de refus. Une description malveillante
  peut quand même influencer l'agent : le garde décide sur les appels, pas sur
  ce que l'agent lit. Les schémas d'entrée sont lus pour typer les arguments,
  et le garde les applique ; un serveur qui ment sur son schéma ne fait que
  restreindre ce qui lui parvient.
- **Les arguments sont contrôlés par l'agent**, donc peut-être par une
  injection de prompt. Une politique doit les traiter comme hostiles :
  résoudre les chemins, analyser les URL strictement, ne pas faire confiance
  à un champ à cause de son nom. L'invite d'approbation les montre à l'humain
  comme du texte non fiable.
- **Une décision est prise à l'arrivée de l'appel.** Une règle qui consulte
  le système de fichiers (un chemin, un lien symbolique) le voit à ce
  moment-là ; ce qui change entre la décision et l'action du serveur amont
  n'est pas vu. Gardez les restrictions propres du serveur amont comme
  seconde barrière.
- **La politique est du code** exécuté avec les droits du garde : ne chargez
  que des politiques de sources de confiance.
- **Le journal d'audit peut contenir des données sensibles** quand
  `redact_arguments` est désactivé, et contient toujours les noms d'outils,
  les raisons et les traces. Protégez-le.
- **Les règles à base de motifs peuvent être contournées** (encodages,
  scripts, alias). Préférez des listes d'outils et d'arguments sûrs connus
  aux listes d'interdits.

## Ce que 0.2 ne fait pas

- Les outils seulement : les ressources et les prompts des serveurs amont ne
  sont pas relayés.
- Les outils sont lus une fois au démarrage (voir
  [Les outils amont](#les-outils-amont)).
- Les requêtes de sampling, d'élicitation et de roots des serveurs amont ne
  sont pas relayées au client (le côté client du garde n'en déclare aucune).
- Une entité de session par processus de garde ; transport stdio seulement.
- Une approbation vaut pour un appel ; elle n'est pas mémorisée.

## Passer de 0.1 à 0.2

- **Limitez la portée de vos règles.** En 0.1, chaque règle voyait chaque
  fait. En 0.2, une règle sans `on=` ni `on_signal=` voit les appels d'outils
  et les événements de verdict, et le garde refuse de démarrer si elle lit un
  champ que l'un d'eux n'a pas (`Field("tool")` sur un événement de verdict).
  Remplacez `condition=Field("tool") == "write_file"` par
  `on=calls("write_file")`, et limitez les règles qui répondent aux
  événements de verdict avec `on=VERDICT`.
- **Un champ absent vaut UNKNOWN**, et non plus faux, et le garde refuse un
  appel quand une règle qui pourrait faire plus qu'autoriser vaut UNKNOWN.
  Utilisez `.exists()` pour les arguments facultatifs.
- **Les arguments suivent les schémas d'entrée des outils.** Un appel dont
  les arguments ne respectent pas le schéma, ou portent un argument non
  déclaré, est désormais refusé avant toute règle.
- **De nouvelles sources de verdict** (`unknown`, `schema`, `limit`,
  `guard`, `approval`) arrivent à l'événement de verdict ; une politique qui
  compte les refus les voit toutes.
- **Les lignes d'audit** gagnent `prev` et `timestamp` ; les appels refusés
  pour leur taille ont `arguments_omitted`. Les journaux écrits par 0.1 sont
  conservés : `verify-audit` compte leurs lignes à part, avant la chaîne.
- **Configuration** : nouvelles clés `[audit] fsync` et `[limits]` ;
  `timeout_seconds` doit être fini.
- **Exemple `destructive_commands.py`** : les commandes qu'aucun motif ne
  reconnaît demandent désormais une approbation par défaut
  (`other_commands = "allow"` rétablit le comportement de 0.1).

## Tests

- Résolution des verdicts, règles indécidables, typage des arguments par les
  schémas d'entrée (montants en texte, nuls, absents et `NaN`), limites aux
  bornes exactes des valeurs sinmonto, vérification des portées au
  démarrage, événement de verdict, approbations et leur nouvelle décision,
  appels simultanés (40 appels, un budget de 7 : exactement 7 passent),
  masquage, validation de la configuration, chaque politique d'exemple.
- Journal d'audit : chaîne, détection d'une ligne modifiée, supprimée,
  insérée ou déplacée, reprise après une ligne coupée, lignes de 0.1,
  horodatages et âges exacts, rétention par nombre et par âge, permissions
  des fichiers, `fsync`, `verify-audit`.
- Un vrai échange MCP sur stdio : un client scripté du SDK officiel démarre
  le garde, qui démarre un faux serveur amont. Couvert : appel autorisé
  transmis, appel refusé expliqué et jamais transmis, refus pour schéma et
  pour taille, outil inconnu, panne du serveur amont, erreur de règle et
  verdict par défaut (échec fermé), journal d'audit impossible à écrire,
  approbation acceptée, refusée, déclinée, annulée, expirée et non prise en
  charge, état de requête forgé, nouvelle tentative avec d'autres arguments,
  approbation en attente à l'arrêt du garde, contenu, chaîne et masquage de
  l'audit, état gardé entre les appels et, avec SQLite, entre les
  redémarrages, échecs de démarrage, règles limitées à des outils absents,
  collisions de noms d'outils et préfixes. Les deux époques du protocole
  (2025-11-25 et 2026-07-28) sont exercées.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bogues et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées.
- Sécurité : voir [`SECURITY.md`](SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'accorde pas l'usage du
  nom.
