# sinmonto-mcp

*[English version](./README.md)*

Un garde de politique pour les appels d'outils des agents IA via le Model
Context Protocol (MCP), construit sur le moteur de décision
[sinmonto](https://github.com/RuleLabs/sinmonto). **La règle décide, le
garde exécute.**

```text
Client MCP  <--stdio-->  sinmonto-mcp  <--stdio-->  serveur(s) MCP en amont
(hôte de l'agent)        politique + audit          (fichiers, shell, HTTP...)
```

Le garde expose les outils d'un ou plusieurs serveurs MCP en amont. Chaque
`tools/call` devient un `Fact` et un `Signal` sinmonto ; votre politique, un
fichier Python de règles sinmonto, rend des effets `ALLOW`, `DENY` ou
`REQUIRE_APPROVAL` ; le garde transmet l'appel, le refuse avec une
explication tirée de la trace de décision, ou demande à un humain. Chaque
décision est écrite dans un journal d'audit, avec sa trace complète.

Statut : 0.1.0, alpha. Python 3.11+. Dépend de `sinmonto` et du SDK Python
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
fonction `register` qui ajoute des règles sinmonto au moteur que le garde
lui donne.

```python
from sinmonto import Field, rule
from sinmonto_mcp import allow, deny, require_approval

def register(engine, settings):
    workdir = settings["workdir"]

    @rule(name="read_only", priority=10, engine=engine,
          condition=Field("tool").in_(("read_file", "list_directory")))
    def read_only(ctx, fact):
        return allow("read_only", "read-only tool")

    @rule(name="writes_in_workdir", priority=100, engine=engine,
          condition=Field("tool") == "write_file")
    def writes_in_workdir(ctx, fact):
        path = str(fact.payload["arguments"].get("path", ""))
        if path.startswith(workdir + "/"):
            return allow("writes_in_workdir", f"inside {workdir}")
        return deny("writes_in_workdir", f"writing outside {workdir} is not allowed")

    @rule(name="commands", priority=50, engine=engine,
          condition=Field("tool") == "run_command")
    def commands(ctx, fact):
        return require_approval("commands", "shell commands need a human")
```

Ce qu'aucune règle ne décide reçoit la décision par défaut, `DENY` sauf si
vous en configurez une autre.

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
```

Un exemple commenté avec toutes les options :
[`examples/guard.toml`](examples/guard.toml).

**3. Vérifiez.** Cette commande charge la politique, lance les serveurs en
amont, liste les outils que verra le client, puis s'arrête :

```bash
sinmonto-mcp --config /home/me/guard/guard.toml --check
```

**4. Branchez votre client MCP sur le garde** à la place du serveur amont.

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

*Tout autre client MCP* (Cursor, votre propre agent...) : déclarez un
serveur stdio dont la commande est `sinmonto-mcp` avec les arguments
`--config /chemin/absolu/guard.toml`. Utilisez des chemins absolus : les
clients lancent les serveurs depuis un dossier que vous ne maîtrisez pas. Si
le client ne trouve pas `sinmonto-mcp`, donnez le chemin complet de
l'exécutable (par exemple celui du `bin/` de votre environnement virtuel).

*Avec uv, sans installation préalable :* utilisez `uvx` comme commande et
`["sinmonto-mcp", "--config", "/chemin/absolu/guard.toml"]` comme arguments
(`uvx --from "sinmonto-mcp[sqlite]" sinmonto-mcp ...` pour l'état de session
SQLite). Au premier lancement, uv télécharge le garde et ses dépendances
dans un environnement mis en cache.

Ce qui a été testé : le garde avec un client scripté du SDK MCP officiel, en
stdio, dans les deux générations du protocole (voir [Tests](#tests)) ; et
Claude Code CLI 2.1.337, où `claude mcp add` puis `claude mcp list` indique
le garde comme connecté. Les extraits pour Claude Desktop et Cursor suivent
le format de configuration documenté par ces clients ; ils n'ont pas été
exécutés dans ces tests.

## Écrire une politique

### Les faits que voient vos règles

Pour chaque appel, le fait (`fact.fact_type == "mcp.tool_call"`) a ce
payload :

| Champ | Valeur |
|---|---|
| `tool` | nom de l'outil vu par le client (avec le `prefix` de l'amont, s'il y en a un) |
| `upstream` | nom du serveur amont dans la configuration |
| `upstream_tool` | nom de l'outil sur le serveur amont |
| `arguments` | les arguments de l'appel (un mapping) |
| `arg.<nom>` | chaque argument de premier niveau, aussi comme champ propre |
| `session` | le `[session] entity_id` configuré |
| `client` | le nom déclaré par le client MCP, ou `None` |

`Field()` lit le premier niveau du payload : préférez `Field("arg.path")` à
une lecture dans `arguments` quand c'est possible, la condition apparaît
alors dans la trace et dans le message de refus. Les actions des règles
peuvent lire tout `fact.payload`.

### Verdicts

`allow(rule_id, reason)`, `deny(rule_id, reason)` et
`require_approval(rule_id, reason)` rendent des `Effect` sinmonto de type
`ALLOW`, `DENY` et `REQUIRE_APPROVAL`. Quand plusieurs règles
correspondent, le verdict le plus fort l'emporte : **`DENY` >
`REQUIRE_APPROVAL` > `ALLOW`**. Les autres types d'effets sont écrits dans
le journal et ne changent pas le verdict.

Le garde est fermé par défaut :

- aucun effet de verdict : `default_verdict` configuré (`deny` s'il est
  absent) ;
- une règle lève une exception, ou la décision contient des erreurs :
  `DENY`, même si une autre règle a autorisé l'appel ;
- le moteur lève une exception (y compris `StaleContextError` quand deux
  gardes partagent un fichier d'état et une session ; pas de réessai
  automatique) : `DENY` ;
- la ligne d'audit ne peut pas être écrite : `DENY` ;
- la politique ne se charge pas ou ne compile pas, ou la configuration est
  invalide : le garde ne démarre pas (code de sortie 1 ou 2, message sur
  stderr, et une ligne `startup_failed` dans le journal quand il est
  accessible).

Un refus arrive au client comme un résultat d'outil avec `isError: true` et
un texte comme :

```text
sinmonto-mcp denied the call to tool 'write_file':
- writes_in_workdir: writing outside /home/me/project is not allowed (condition: tool eq 'write_file')
```

### État de session

Le garde tient un contexte sinmonto par session (`[session] entity_id`).
Après chaque décision, il soumet le verdict final à votre politique sous la
forme d'un second fait (`fact.fact_type == "mcp.verdict"`) avec les champs
`verdict`, `source` (`rule`, `default` ou `error`), `called_tool`,
`called_upstream` et `call_id`. Les règles peuvent y répondre par des deltas
de contexte, par exemple pour compter les refus et suspendre la session ;
voir [`examples/policies/suspend_after_denials.py`](examples/policies/suspend_after_denials.py).
Écrivez des conditions qui distinguent les deux types : `Field("tool")`
n'existe que dans les faits d'appel, `Field("verdict")` que dans les faits
de verdict. Une règle sans condition voit les deux.

Avec `[state] backend = "memory"` (défaut), l'état vit aussi longtemps que
le processus du garde. Avec `backend = "sqlite"`, il est gardé dans un
fichier par `sinmonto-sqlite` et survit aux redémarrages.

La politique est compilée une fois au démarrage : la changer demande de
redémarrer le garde. La table `[policy.settings]` est transmise à
`register(engine, settings)`, pour qu'un même fichier de politique serve à
plusieurs configurations.

### Politiques d'exemple

Dans [`examples/policies/`](examples/policies/), chacune testée :

- `workdir_writes.py` : écritures de fichiers seulement dans un dossier de
  travail (chemins résolus, `..` et liens symboliques compris) ;
- `destructive_commands.py` : refuse ou soumet à validation les commandes
  shell destructrices (`rm -rf /`, `git push --force`, `DROP TABLE`,
  `terraform destroy`...). La reconnaissance de motifs est une heuristique,
  pas un bac à sable ;
- `outbound_data.py` : les outils réseau ne joignent que des hôtes
  autorisés ;
- `suspend_after_denials.py` : suspend une session après N refus.

## Validation humaine

`REQUIRE_APPROVAL` utilise l'élicitation MCP (mode formulaire) :
l'utilisateur voit l'outil, le serveur, les raisons de la politique et les
arguments, et répond oui ou non. Seul un `approve: true` explicite laisse
passer l'appel, une seule fois. Un refus, une annulation, une réponse
malformée ou une absence de réponse dans `[approval] timeout_seconds`
(défaut 120) refusent l'appel.

- Les clients qui passent par la poignée de main `initialize` (protocole
  jusqu'à 2025-11-25) reçoivent une requête `elicitation/create`.
- Les clients en protocole 2026-07-28 reçoivent un résultat `input_required`
  et relancent l'appel avec la réponse. L'état de la requête est un jeton
  aléatoire ; la décision en attente reste dans le garde, liée à cet outil et
  à ces arguments, utilisable une fois, jusqu'au délai. Un jeton forgé ou
  rejoué est refusé.
- Un client qui n'a pas déclaré la capacité d'élicitation reçoit un refus
  qui le dit.

La prise en charge de l'élicitation dépend de chaque client ; ce garde a été
testé avec le client scripté du SDK dans les deux générations du protocole.

## Journal d'audit

`[audit] path` est obligatoire. Chaque décision est une ligne JSON : instant,
session, client, outil, amont, verdict final, verdict de la politique,
source, raisons, effets, résultat de la validation, trace complète de la
décision (chaque condition, vraie ou fausse) et trace de l'événement de
verdict. Dans le flux 2026-07-28, une demande de validation ajoute une ligne
`approval_requested`.

Avec `redact_arguments = true` (défaut), les valeurs des arguments sont
remplacées par `"<redacted>"`, dans le champ `arguments` et dans la trace
(valeurs lues pour les conditions sur `arg.*` et `arguments`). Non masqués :
les raisons écrites par vos règles, et le texte d'une erreur levée par une
règle. Avec `redact_arguments = false`, le journal peut contenir des secrets
passés en arguments.

Le fichier est créé avec les permissions `0600`. Sa taille est bornée par
une politique de rétention sur le nombre et sur l'âge des enregistrements :

- **nombre** : quand `audit.jsonl` contient `max_records` enregistrements
  (10 000 par défaut), il devient `audit.jsonl.1`, qui remplace l'archive
  précédente, et un nouveau fichier commence. Au plus `2 × max_records`
  enregistrements sont sur le disque ;
- **âge** : les enregistrements plus anciens que `max_age_days` (30 par
  défaut) sont retirés des deux fichiers. L'âge se mesure avec l'horloge du
  garde, celle qui est injectée dans le moteur. Le nettoyage a lieu à la
  première écriture après le démarrage, puis au plus toutes les heures (ou
  un dixième de `max_age_days` si c'est plus court), lors d'une écriture :
  un enregistrement expiré peut rester jusqu'à ce délai après son
  expiration, et tant que le garde est arrêté.

Les décisions les plus anciennes sont effacées : pour les garder plus
longtemps, copiez les fichiers ailleurs avant leur rotation. Un seul
processus de garde par fichier de journal.

## Référence de configuration

| Clé | Défaut | Rôle |
|---|---|---|
| `[policy] path` | obligatoire | fichier de politique |
| `[policy] default_verdict` | `"deny"` | verdict quand aucune règle ne décide : `deny`, `allow`, `require_approval` |
| `[policy.settings]` | `{}` | transmis à `register(engine, settings)` |
| `[session] entity_id` | `"default"` | entité de l'état de session |
| `[state] backend` | `"memory"` | `memory` ou `sqlite` |
| `[state] path` | | fichier d'état, obligatoire avec `sqlite` |
| `[state] namespace` | `""` | espace de noms sinmonto-sqlite |
| `[audit] path` | obligatoire | journal d'audit (JSON Lines) |
| `[audit] redact_arguments` | `true` | masquer les valeurs des arguments |
| `[audit] max_records` | `10000` | enregistrements par fichier avant rotation (une archive gardée) |
| `[audit] max_age_days` | `30` | les enregistrements plus anciens sont retirés |
| `[approval] timeout_seconds` | `120` | attente d'une réponse humaine |
| `[[upstream]] name` | obligatoire | `[A-Za-z0-9_-]`, unique |
| `[[upstream]] command`, `args` | obligatoire, `[]` | lancement du serveur (stdio) |
| `[[upstream]] env` | `{}` | variables ajoutées à un environnement minimal (`PATH`, `HOME`...) |
| `[[upstream]] cwd` | | dossier de travail du serveur |
| `[[upstream]] prefix` | `""` | préfixe des noms d'outils exposés |

Une clé inconnue est une erreur. Les chemins relatifs sont résolus depuis le
dossier du fichier de configuration. Deux amonts qui exposent le même nom
d'outil sans préfixes distincts arrêtent le garde au démarrage.

## Modèle de menace

- **Une couche de politique, pas un bac à sable.** Un appel autorisé
  s'exécute avec tous les droits du serveur amont. Lancez les serveurs amont
  avec le moins de privilèges possible.
- **Le garde ne voit que ce qui passe par lui.** Un agent qui a un autre
  moyen d'agir (un shell, un autre serveur MCP, les outils intégrés du
  client) n'est pas contrôlé par ce garde.
- **Les descriptions et schémas d'outils venant de l'amont ne sont pas
  fiables.** Ils sont relayés au client tels quels, jamais interprétés par le
  garde et jamais recopiés dans les messages de refus. Une description
  malveillante peut quand même influencer l'agent : le garde décide sur les
  appels, pas sur ce que l'agent lit.
- **Les arguments sont contrôlés par l'agent**, donc potentiellement par une
  injection de prompt. Une politique doit les traiter comme hostiles :
  normaliser les chemins, analyser les URL, ne pas faire confiance à un champ
  pour son nom. La demande de validation les présente à l'humain comme du
  texte non fiable.
- **La politique est du code** exécuté avec les droits du garde : ne chargez
  que des politiques de sources sûres.
- **Le journal d'audit peut contenir des données sensibles** quand
  `redact_arguments` est désactivé, et contient toujours les noms d'outils,
  les raisons et les traces. Protégez-le.
- **Les règles à base de motifs peuvent être contournées** (encodages,
  scripts, alias). Préférez des listes d'autorisation d'outils et
  d'arguments connus plutôt que des listes d'interdiction.

## Limites de la 0.1

- Outils seulement : les ressources et prompts de l'amont ne sont pas
  relayés.
- La liste d'outils est lue une fois au démarrage (`tools/list_changed`
  n'est pas suivi).
- Les requêtes de sampling, d'élicitation et de roots venant des serveurs
  amont ne sont pas relayées au client (le côté client du garde n'en déclare
  aucune).
- Une entité de session par processus de garde ; transport stdio seulement.
- Une validation vaut pour un seul appel ; elle n'est pas mémorisée.

## Tests

- Résolution des verdicts, validation de la configuration, masquage,
  horloge, erreurs de démarrage, rétention du journal (nombre et âge),
  chaque politique d'exemple.
- Un vrai échange MCP en stdio : un client scripté du SDK officiel lance le
  garde, qui lance un faux serveur amont. Couvert : appel autorisé transmis,
  appel refusé expliqué et jamais transmis, outil inconnu, panne de l'amont,
  erreur de règle et décision par défaut (fermeture), journal impossible à
  écrire, validation acceptée, refusée, déclinée, annulée, expirée et non
  prise en charge, état de requête forgé, contenu et masquage du journal,
  état conservé entre appels et, avec SQLite, entre redémarrages, échecs de
  démarrage, collisions de noms d'outils et préfixes. Les deux générations du
  protocole (2025-11-25 et 2026-07-28) sont couvertes.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées.
- Sécurité : voir [`SECURITY.md`](SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'en accorde pas l'usage.
