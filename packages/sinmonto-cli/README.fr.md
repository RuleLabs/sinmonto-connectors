# sinmonto-cli

*[English version](./README.md)*

La commande `sinmonto` : évaluer des règles [sinmonto](https://github.com/RuleLabs/sinmonto)
sans écrire d'application Python. Depuis un terminal, un script shell, un job
de CI, ou un programme dans n'importe quel langage qui lance la commande et
lit du JSON. Les règles restent en Python, dans un fichier de politique ; les
événements et les décisions sont en JSON.

État : 0.2.0, alpha. Python 3.11+. Dépend de `sinmonto>=0.2,<0.3` et de la
seule bibliothèque standard.

> **État des entités :** par défaut, les contextes vivent en mémoire et sont
> **perdus à la fin de la commande** (les lignes d'un même `--batch` les
> partagent). Pour les garder d'une exécution à l'autre, utiliser
> `--state FICHIER` (demande `sinmonto-cli[sqlite]`).

## Installation

```bash
pip install sinmonto-cli            # the sinmonto command
pip install "sinmonto-cli[sqlite]"  # plus --state (sinmonto-sqlite)
```

## Démarrage rapide

Une politique est un fichier Python qui définit `register(engine, settings)`
et ajoute des règles sinmonto au moteur. Celle-ci ([`examples/policies/iot_overheat.py`](examples/policies/iot_overheat.py))
lève une alerte quand un capteur lit plus de 80 °C. Un événement décrit un
fait pour une entité ([`examples/events/reading.json`](examples/events/reading.json)) :

```json
{
  "entity_id": "sensor-12",
  "fact": {"type": "reading", "payload": {"celsius": 91, "zone": "boiler"}}
}
```

Vérifier la politique, puis évaluer l'événement :

```bash
sinmonto check examples/policies/iot_overheat.py
sinmonto eval examples/policies/iot_overheat.py examples/events/reading.json --now 1767225600 --format text
```

```text
decision for sensor-12 (signal 91bc75b7-398d-5506-9578-6c21e638eea1), context v1, errors: no, unknowns: no
effects:
  ALERT from overheat: {'celsius': 91, 'alerts': 1}
contexts written:
  sensor-12 v1: {'alerts': 1}
rules, in evaluation order:
  [match]    overheat (priority 10, hop 0)
               celsius gt 80 -> true (actual: 91)
  [no match] normal_reading (priority 0, hop 0)
               celsius le 80 -> false (actual: 91)
```

Sans `--format text`, la décision est en JSON :

```json
{
  "schema": "sinmonto-cli.decision.v2",
  "signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
  "entity_id": "sensor-12",
  "effects": [
    {
      "effect_type": "ALERT",
      "rule_id": "overheat",
      "payload": {"t":"dict","v":[["celsius",91],["alerts",1]]}
    }
  ],
  "has_errors": false,
  "has_unknowns": false,
  "unknown_rules": [],
  "context_version": 1,
  "contexts": {
    "sensor-12": {
      "version": 1,
      "timestamp": "1767225600",
      "causality": [
        "436c861d-7a3b-5993-842e-29c13601507a"
      ],
      "values": {"t":"dict","v":[["alerts",1]]}
    }
  },
  "trace": {
    "trace_id": "9c825997-51a0-5c58-918b-838a5d7865fc",
    "evaluation_order": [
      "overheat",
      "normal_reading"
    ],
    "hops": [
      {
        "signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
        "entity_id": "sensor-12",
        "depth": 0,
        "parent_signal_id": null,
        "status": "evaluated",
        "context_version": 1
      }
    ],
    "rules": [
      {
        "rule_id": "overheat",
        "priority": 10,
        "outcome": "matched",
        "hop": 0,
        "entity_id": "sensor-12",
        "trigger_signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
        "error": null,
        "condition": {
          "kind": "field",
          "description": "celsius gt 80",
          "truth": "true",
          "actual_value": 91,
          "detail": null,
          "children": []
        }
      },
      {
        "rule_id": "normal_reading",
        "priority": 0,
        "outcome": "not_matched",
        "hop": 0,
        "entity_id": "sensor-12",
        "trigger_signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
        "error": null,
        "condition": {
          "kind": "field",
          "description": "celsius le 80",
          "truth": "false",
          "actual_value": 91,
          "detail": null,
          "children": []
        }
      }
    ]
  }
}
```

D'autres exemples, chacun avec ses événements, dans [`examples/`](examples/) :
connexions échouées et verrouillage de compte (`login_attempts.py`), revue de
paiements (`payment_review.py`, à lancer avec `--decimal`), appels d'outils
d'un agent IA (`agent_tools.py`).

## Politiques

Un fichier de politique définit `register(engine, settings)` : la commande
construit le moteur, appelle `register`, puis `compile()`. `--settings
FICHIER` donne l'objet JSON passé comme `settings` (`{}` par défaut). Ce
qu'une politique ou une règle affiche va sur stderr, jamais dans la sortie.

Comme la commande construit le moteur, un fichier de politique peut aussi
déclarer, au niveau du module, ce que seul le constructeur du moteur accepte :

- `FACT_SCHEMAS` : une liste de `sinmonto.FactSchema`. Un fait d'un type
  déclaré est vérifié avant toute règle : un fait qui ne suit pas son schéma
  est une entrée invalide (code de sortie 3, code d'erreur
  `schema_violation`). `compile()` refuse une règle portée par `on=` dont la
  condition ne peut jamais être vraie, ou jamais fausse, sur un fait valide.
- `ENGINE_CONFIG` : un `sinmonto.EngineConfig` (`rule_error_policy`,
  `max_derived_depth`).

Les politiques d'exemple déclarent leurs schémas, portent chaque règle sur
son type de fait avec `on=` et déclarent ce que chaque règle produit
(`emits`, `writes`, `derives`) ; `sinmonto check` montre alors qu'aucune de
leurs règles ne peut être inconnue.

`sinmonto check` décrit une politique : schémas, configuration du moteur, et
pour chaque règle sa priorité, sa portée, sa condition, les valeurs de vérité
que la condition peut prendre (`true`, `false`, `unknown`), sa déclaration,
ainsi que l'empreinte du moteur. `--format json` donne la même chose sous
forme d'enregistrement (`"schema": "sinmonto-cli.check.v2"`).

La convention de fichier est celle de [sinmonto-mcp](../sinmonto-mcp/), mais
une politique de garde est décidée par le garde, qui construit des faits
d'appel d'outil typés à partir des schémas des serveurs et produit des
événements de verdict : la vérifier avec `sinmonto-mcp --check`, face aux
vrais serveurs. Le garde refuse un fichier de politique qui définit
`FACT_SCHEMAS` ou `ENGINE_CONFIG`.

## Événements (entrée)

Un objet JSON par événement : un fichier, l'entrée standard, ou une ligne par
événement avec `--batch`.

| Champ | Obligatoire | Sens |
|---|---|---|
| `entity_id` | oui | chaîne non vide : l'entité dont les règles voient le contexte |
| `fact` | non | sans fait, le signal est un minuteur |
| `fact.type` | avec `fact` | chaîne non vide (`Fact.fact_type`) |
| `fact.payload` | avec `fact` | les valeurs que lisent les conditions (voir plus bas) |
| `fact.id` | non | UUID en chaîne (par défaut : généré) |
| `fact.timestamp` | non | nombre ou chaîne numérique, lu exactement comme `Decimal` (par défaut : l'horloge de la commande) |
| `fact.causality` | non | liste d'UUID en chaînes |
| `signal.type` | non | par défaut : le type du fait, ou `"timer"` |
| `signal.id`, `signal.timestamp` | non | comme pour le fait |

- **JSON strict**, lu en UTF-8 (une marque d'ordre d'octets en tête est
  acceptée) : `NaN` et `Infinity` sont refusés, ainsi qu'un objet avec une
  clé en double, que les analyseurs JSON lisent différemment.
- **Payloads.** Avec `--payloads json` (par défaut), le payload est un objet
  JSON. Un nombre non entier est lu comme le `float` le plus proche, ou
  exactement comme un `Decimal` avec `--decimal` (à utiliser pour des
  montants) ; un nombre trop grand pour un float (`1e400`) est refusé au lieu
  de devenir un infini. Avec `--payloads format1`, le payload est
  l'[encodage format 1](https://github.com/RuleLabs/sinmonto/blob/main/docs/fr/codec-format.md)
  d'un mapping, `{"t":"dict","v":[[clé, valeur], ...]}`, qui porte
  exactement toute valeur de l'univers sinmonto : décimaux, dates et
  instants, UUID, octets, tuples, ensembles, clés non textuelles. Les espaces
  et l'écriture des nombres en JSON sont libres ; la structure doit suivre le
  format (étiquettes, ensembles triés).
- **Taille.** Un événement plus gros que `--max-event-bytes` (1 Mio par
  défaut) est une entrée invalide ; dans un lot, la ligne reçoit une ligne
  d'erreur et le lot continue. Les payloads imbriqués sur plus de 100 niveaux
  sont refusés.
- Les champs inconnus et les types faux sont des entrées invalides (code de
  sortie 3), avec un message qui nomme le champ.
- Un événement n'est que de la donnée : il n'est jamais évalué ni importé.

## Décisions (sortie)

Un objet JSON par décision (`"schema": "sinmonto-cli.decision.v2"`) :

- `signal_id`, `entity_id`, `effects` (`effect_type`, `rule_id`,
  `payload`), `has_errors`, `has_unknowns`, `unknown_rules` (les règles dont
  la condition était inconnue, dans l'ordre d'évaluation), `context_version` ;
- `contexts` : chaque contexte écrit par l'évaluation, par entité, avec sa
  `version`, son `timestamp`, sa `causality` et ses `values`. Ce sont les
  contextes que cette évaluation a enregistrés, même si un autre processus
  écrit les mêmes entités juste après ;
- `trace` : `trace_id`, `evaluation_order`, `hops` (chaque signal de la
  cascade : `signal_id`, `entity_id`, `depth`, `parent_signal_id`, `status`,
  `context_version`) et, pour chaque règle candidate, `rule_id`, `priority`,
  `outcome` (`matched`, `not_matched`, `unknown` ou `error`), `hop`,
  `entity_id`, `trigger_signal_id`, `error` et l'arbre `condition`
  (`kind`, `description`, `truth`, `actual_value`, `detail`, `children`).
  `detail` dit pourquoi un champ est inconnu (`"field 'amount' is missing"`).

**Les valeurs sont exactes.** Les payloads d'effets, les valeurs des
contextes et les valeurs lues par les conditions sont écrites dans le format
canonique 1 de sinmonto : un seul encodage par valeur, chaque type conservé
(`{"t":"decimal","v":"1000.10"}` est un décimal, `"1000.10"` une chaîne).
Les entiers, textes, booléens, `null`, floats finis et listes sont du JSON
simple. Chaque valeur est écrite sur une ligne, dans son texte canonique,
même dans une décision indentée. Pour en relire une en Python :

```python
import json
from sinmonto import codec

decision = json.loads(output)
payload = codec.decode(json.dumps(decision["effects"][0]["payload"], separators=(",", ":")))
```

Les identifiants sont des chaînes ; les instants, des chaînes décimales
exactes. Une décision seule est indentée ; avec `--batch`, chaque décision
tient sur une ligne.

Avec `--format text`, la décision est un arbre pour les humains : les
valeurs sont écrites comme des littéraux Python, les règles sont marquées
`[match]`, `[no match]`, `[unknown]` (avec la raison) ou `[error]` (avec le
message), et une cascade liste ses signaux. Les caractères non imprimables
des noms et des messages sont échappés, pour qu'un événement ne puisse pas
fabriquer de fausses lignes.

## Mode lot

```bash
sinmonto eval examples/policies/login_attempts.py examples/events/logins.jsonl --batch
```

Un événement par ligne d'entrée, une décision par ligne de sortie (JSON
Lines), écrite et vidée au fil de l'évaluation. Les lignes vides sont
ignorées. Les contextes sont partagés par les lignes de l'exécution. Une
ligne invalide donne une ligne d'erreur à sa place
(`"schema": "sinmonto-cli.error.v2"`), et le lot continue :

```json
{"schema":"sinmonto-cli.error.v2","line":2,"error":{"code":"invalid_input","message":"event: expected a JSON object"}}
```

Codes d'erreur : `invalid_input`, `schema_violation`, `rule_error` (une règle
a échoué sous `rule_error_policy="fail_loud"`) et `runtime_error`.

## Codes de sortie

| Code | Sens |
|---|---|
| 0 | succès |
| 1 | `--fail-on` : une décision a produit un effet d'un type listé |
| 2 | erreur d'usage (option invalide, `--state` sans `sinmonto-cli[sqlite]`) |
| 3 | entrée invalide (fichier illisible, JSON invalide, événement invalide, événement trop gros, fait qui ne suit pas son schéma) |
| 4 | politique ou réglages invalides (fichier absent, erreur d'import, `FACT_SCHEMAS` ou `ENGINE_CONFIG` invalide, échec de `register()` ou `compile()`, `--settings` illisible) |
| 5 | erreurs de règles : une décision a `has_errors` (une règle a levé une exception, un signal dérivé a été abandonné), ou une règle a échoué sous `fail_loud` |
| 6 | erreur d'exécution : `ClockError`, `StaleContextError`, `BackendError` (fichier d'état), sortie fermée |
| 7 | inconnues : une décision a `has_unknowns`, une règle candidate n'a pas pu décider |

Dans un lot, l'issue la plus grave l'emporte : 6 > 3 > 5 > 7 > 1 > 0. Les
codes 2 et 4 arrêtent la commande avant toute évaluation.

Une condition est inconnue quand on ne peut pas y répondre sur le fait : un
champ absent, des valeurs incomparables (un texte et un nombre), un NaN. La
règle ne se déclenche pas, et le code 7 le dit au lieu de laisser passer la
décision pour complète. Porter les règles avec `on=` et déclarer
`FACT_SCHEMAS` : `sinmonto check` montre alors quelles règles peuvent encore
être inconnues.

## Sortie reproductible

L'horloge de la commande est injectée dans le moteur ; le moteur ne lit
jamais l'heure. Avec `--now T`, chaque événement est évalué à l'instant `T`,
et les identifiants absents des événements sont dérivés de l'entrée (UUID
version 5 du numéro de ligne, de la lecture du payload et du texte de
l'événement). La même entrée et la même politique donnent alors une sortie
identique octet pour octet, `trace_id` compris (sinmonto 0.2 le dérive du
moteur et de l'évaluation) :

```bash
sinmonto eval policy.py events.jsonl --batch --now 1767225600 > expected.jsonl
```

Sans `--now`, l'horloge est celle du système, en nanosecondes, et ne recule
jamais.

## État entre deux exécutions

```bash
sinmonto eval examples/policies/iot_overheat.py examples/events/reading.json --state state.db
```

Avec `--state FICHIER`, les contextes des entités sont gardés dans ce fichier
SQLite (sinmonto-sqlite) d'une exécution à l'autre ; `--namespace NOM` sépare
des locataires dans un même fichier. Les faits ne sont pas gardés. Sans
`--now`, l'horloge ne passe jamais derrière le contexte enregistré d'une
entité que le moteur charge, pour l'entité racine comme pour celles d'une
cascade : un contexte enregistré par une horloge en avance ne cause pas
d'erreur. Un `--now` antérieur à un contexte enregistré fait lever
`ClockError` par le moteur (code de sortie 6), comme son contrat l'exige.

## Depuis un script shell ou un job de CI

[`examples/shell/ci_gate.sh`](examples/shell/ci_gate.sh) échoue quand l'un
des appels d'outils prévus par un agent est refusé :

```bash
#!/usr/bin/env bash
# Fail a CI job when one of the tool calls an AI agent plans is denied.
# Usage: ci_gate.sh [POLICY] [EVENTS]   (run from packages/sinmonto-cli)
set -u
policy="${1:-examples/policies/agent_tools.py}"
events="${2:-examples/events/agent_calls.jsonl}"

sinmonto eval "$policy" "$events" --batch --format text --fail-on DENY
status=$?

case "$status" in
  0) echo "gate: passed" ;;
  1) echo "gate: at least one call is denied" ;;
  7) echo "gate: a rule could not decide on a call (unknown)" ;;
  *) echo "gate: error, exit code $status" ;;
esac
exit "$status"
```

## Depuis un autre langage

Tout langage qui sait lancer un processus et lire des lignes peut utiliser la
commande. [`examples/node/stream.mjs`](examples/node/stream.mjs) envoie des
relevés de capteur à `sinmonto eval --batch` et lit une décision par ligne :

```js
// Send sensor readings to `sinmonto eval --batch` and read one decision per
// line. Run from packages/sinmonto-cli: node examples/node/stream.mjs
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

const child = spawn("sinmonto", ["eval", "examples/policies/iot_overheat.py", "--batch"], {
  stdio: ["pipe", "pipe", "inherit"],
});

for (const celsius of [72, 85, 91, 95]) {
  const event = { entity_id: "sensor-12", fact: { type: "reading", payload: { celsius } } };
  child.stdin.write(JSON.stringify(event) + "\n");
}
child.stdin.end();

for await (const line of createInterface({ input: child.stdout })) {
  const decision = JSON.parse(line);
  const effects = decision.effects.map((e) => e.effect_type).join(", ") || "no effect";
  console.log(`${decision.entity_id} v${decision.context_version}: ${effects}`);
}

const code = await new Promise((resolve) => child.on("close", resolve));
process.exit(code);
```

Il affiche :

```text
sensor-12 v1: no effect
sensor-12 v2: ALERT
sensor-12 v3: ALERT
sensor-12 v4: ALERT, MAINTENANCE
```

## Options

```text
sinmonto check POLICY [--settings FILE] [--format text|json]
sinmonto eval  POLICY [INPUT] [--batch] [--settings FILE] [--format json|text]
               [--now DECIMAL] [--state FILE] [--namespace NAME]
               [--fail-on EFFECT_TYPE ...] [--payloads json|format1] [--decimal]
               [--max-event-bytes N]
sinmonto --version
```

`INPUT` est un fichier, ou `-` (par défaut) pour l'entrée standard.
`sinmonto --help` et `sinmonto eval --help` décrivent chaque option et les
codes de sortie. `--settings` est aussi du JSON strict ; ses nombres non
entiers sont des floats.

## Modèle de menace

- **La politique est du code** : la commande l'importe et l'exécute avec vos
  droits, comme un script. Ne chargez jamais une politique en laquelle vous
  n'avez pas confiance.
- **Les événements sont des données** : lus en JSON strict, vérifiés, bornés
  en taille, jamais évalués. Une règle qui reçoit des événements d'une source
  non fiable doit traiter leurs valeurs comme hostiles.
- La sortie et le fichier `--state` contiennent des valeurs des événements et
  des contextes : les protéger comme des données applicatives.

Voir [`SECURITY.md`](SECURITY.md).

## Ce que la 0.2 ne fait pas

- Les règles s'écrivent en Python : pas de règles déclaratives (YAML, JSON).
- Pas de service HTTP : la commande évalue et se termine.
- `--state` garde les contextes, pas les faits.

## Passer de la 0.1 à la 0.2

- Les enregistrements passent en version 2 (`decision.v2`, `error.v2`,
  `check.v2`). Dans une décision, `context` et `evaluated_at` sont remplacés
  par `contexts` (chaque entité écrite), les règles ont `outcome` au lieu de
  `matched`, les conditions `truth` au lieu de `result`, avec en plus
  `has_unknowns`, `unknown_rules`, `hops` et `detail`.
- Les valeurs sont exactes (format 1) au lieu d'une conversion avec perte : un
  décimal s'écrit `{"t":"decimal","v":"1.20"}` et non plus `"1.20"` ; un
  mapping à l'intérieur d'une valeur s'écrit `{"t":"dict","v":[...]}`.
- `--omit-trace-id` disparaît : `trace_id` est déterministe.
- Nouveau code de sortie 7 pour les conditions inconnues. Avec sinmonto 0.2,
  un champ absent est inconnu, pas faux : porter les règles avec `on=` ou
  tester `exists()`.
- L'entrée est plus stricte : clés en double et nombres trop grands pour un
  float refusés, événements limités à `--max-event-bytes`, et un fait qui ne
  suit pas un schéma déclaré est refusé.
- Une politique peut déclarer `FACT_SCHEMAS` et `ENGINE_CONFIG`.

## Tests

Les tests lancent la vraie commande dans un sous-processus : `check` en texte
et en JSON, `eval` depuis un fichier et depuis stdin, sorties JSON et texte,
valeurs exactes relues avec le codec, payloads en format 1, cascades sur
plusieurs entités, mode lot avec lignes d'erreur, limites de taille, entrée
UTF-8, chaque code de sortie et leur priorité, `--fail-on`, sortie identique
octet pour octet avec `--now`, état gardé entre deux exécutions avec SQLite
(et perdu sans), un contexte enregistré daté dans le futur, les quatre
exemples de domaine, le script shell ci-dessus et le programme Node.js
ci-dessus (en CI). Un test vérifie que la commande n'importe que des noms
publics de sinmonto, et que son chargeur de politique se comporte comme
celui de sinmonto-mcp.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées.
- Sécurité : voir [`SECURITY.md`](SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'accorde pas l'usage du
  nom.
