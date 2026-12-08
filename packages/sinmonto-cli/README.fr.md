# sinmonto-cli

*[English version](./README.md)*

La commande `sinmonto` : évaluer des règles [sinmonto](https://github.com/RuleLabs/sinmonto)
sans écrire d'application Python. Depuis un terminal, un script shell, une
CI, ou un programme dans n'importe quel langage qui lance la commande et lit
du JSON. Les règles restent en Python, dans un fichier de politique ; les
événements et les décisions sont en JSON.

Statut : 0.1.0, alpha. Python 3.11+. Dépend de `sinmonto>=0.1.0,<0.2` et de
la bibliothèque standard seulement.

> **État :** par défaut, les contextes des entités vivent en mémoire et sont
> **perdus à la fin de la commande** (les lignes d'un même lancement
> `--batch` les partagent). Pour les garder d'un appel à l'autre, utilisez
> `--state FICHIER` (extra `sinmonto-cli[sqlite]`).

## Installation

```bash
pip install sinmonto-cli            # the sinmonto command
pip install "sinmonto-cli[sqlite]"  # plus --state (sinmonto-sqlite)
```

## Démarrage rapide

Une politique est un fichier Python qui définit `register(engine, settings)`
et ajoute des règles sinmonto au moteur. Celle-ci
([`examples/policies/iot_overheat.py`](examples/policies/iot_overheat.py))
lève une alerte quand un capteur dépasse 80 °C. Un événement décrit un fait
pour une entité ([`examples/events/reading.json`](examples/events/reading.json)) :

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
decision for sensor-12 (signal 761b14f9-395a-5ba6-867c-b4578d4daf11), context v1, errors: no
effects:
  ALERT from overheat: {"celsius": 91, "alerts": 1}
rules, in evaluation order:
  [match]    overheat (priority 10, hop 0)
               celsius gt 80 -> True (actual: 91)
  [no match] normal_reading (priority 0, hop 0)
               celsius lte 80 -> False (actual: 91)
```

Sans `--format text`, la décision est en JSON (ici avec `--omit-trace-id`) :

```json
{
  "schema": "sinmonto-cli.decision.v1",
  "signal_id": "761b14f9-395a-5ba6-867c-b4578d4daf11",
  "entity_id": "sensor-12",
  "effects": [
    {
      "effect_type": "ALERT",
      "rule_id": "overheat",
      "payload": {
        "celsius": 91,
        "alerts": 1
      }
    }
  ],
  "has_errors": false,
  "context_version": 1,
  "context": {
    "alerts": 1
  },
  "evaluated_at": "1767225600",
  "trace": {
    "evaluation_order": [
      "overheat",
      "normal_reading"
    ],
    "rules": [
      {
        "rule_id": "overheat",
        "priority": 10,
        "matched": true,
        "hop": 0,
        "trigger_signal_id": "761b14f9-395a-5ba6-867c-b4578d4daf11",
        "condition": {
          "kind": "field",
          "description": "celsius gt 80",
          "result": true,
          "actual_value": 91,
          "children": []
        }
      },
      {
        "rule_id": "normal_reading",
        "priority": 0,
        "matched": false,
        "hop": 0,
        "trigger_signal_id": "761b14f9-395a-5ba6-867c-b4578d4daf11",
        "condition": {
          "kind": "field",
          "description": "celsius lte 80",
          "result": false,
          "actual_value": 91,
          "children": []
        }
      }
    ]
  }
}
```

D'autres exemples, chacun avec ses événements dans [`examples/`](examples/) :
échecs de connexion et verrouillage de compte (`login_attempts.py`), revue
de paiements (`payment_review.py`, à lancer avec `--decimal`), appels
d'outils d'un agent IA (`agent_tools.py`).

## Événements (entrée)

Un objet JSON par événement : un fichier, l'entrée standard, ou une ligne
par événement avec `--batch`.

| Champ | Obligatoire | Rôle |
|---|---|---|
| `entity_id` | oui | texte non vide : l'entité dont les règles voient le contexte |
| `fact` | non | sans fait, le signal est un minuteur |
| `fact.type` | avec `fact` | texte non vide (`Fact.fact_type`) |
| `fact.payload` | avec `fact` | objet JSON : ce que lisent les conditions `Field(...)` |
| `fact.id` | non | UUID en texte (par défaut : généré) |
| `fact.timestamp` | non | nombre ou texte numérique, lu en `Decimal` (par défaut : l'horloge de la commande) |
| `fact.causality` | non | liste d'UUID en texte |
| `signal.type` | non | par défaut : le type du fait, ou `"timer"` |
| `signal.id`, `signal.timestamp` | non | comme pour le fait |

- JSON strict : `NaN` et `Infinity` sont refusés. Les nombres non entiers
  sont des `float` par défaut, des `Decimal` avec `--decimal` (à utiliser
  pour des montants exacts).
- Un champ inconnu, un type faux ou un payload imbriqué sur plus de 100
  niveaux sont une entrée invalide (code 3), avec un message qui nomme le
  champ.
- Les valeurs du payload sont du JSON simple : pas de décodage d'UUID,
  d'octets ou d'ensembles à l'entrée.
- Un événement n'est que de la donnée : il n'est jamais évalué ni importé.

## Décisions (sortie)

Un objet JSON par décision (`"schema": "sinmonto-cli.decision.v1"`) :
`signal_id`, `entity_id`, `effects` (`effect_type`, `rule_id`, `payload`),
`has_errors`, `context_version`, `context` (le contexte de l'entité racine
après la décision), `evaluated_at`, et `trace` avec `trace_id`,
`evaluation_order` et, pour chaque règle évaluée, `rule_id`, `priority`,
`matched`, `hop`, `trigger_signal_id` et l'arbre complet `condition`
(`kind`, `description`, `result`, `actual_value`, `children`). Dans une
cascade sur plusieurs entités, `context` est celui de l'entité racine
seulement.

Les valeurs que JSON ne sait pas représenter sont converties, la sortie
n'est donc pas un aller-retour sans perte : `Decimal` → texte exact
(`"1.20"`), `UUID` → texte, `bytes` → texte base64, tuple → tableau,
ensemble → tableau trié par le texte JSON des éléments, `float` non fini →
`"NaN"`, `"Infinity"` ou `"-Infinity"`, autres objets → leur `repr`, clés
non textuelles → texte.

Une décision seule est indentée ; en `--batch`, chaque décision tient sur une
ligne.

## Mode lot

```bash
sinmonto eval examples/policies/login_attempts.py examples/events/logins.jsonl --batch
```

Un événement par ligne en entrée, une décision par ligne en sortie (JSON
Lines), écrite et envoyée dès que la ligne est évaluée. Les lignes vides sont
ignorées. Les contextes sont partagés par les lignes du lancement. Une ligne
invalide donne une ligne d'erreur à sa place, et le lot continue :

```json
{"schema":"sinmonto-cli.error.v1","line":2,"error":{"code":"invalid_input","message":"event: expected a JSON object"}}
```

## Codes de sortie

| Code | Signification |
|---|---|
| 0 | succès |
| 1 | `--fail-on` : une décision a produit un effet d'un type demandé |
| 2 | usage : option invalide, `--state` sans `sinmonto-cli[sqlite]` |
| 3 | entrée invalide : fichier illisible, JSON invalide, événement invalide |
| 4 | politique ou réglages invalides : fichier absent, erreur à l'import, échec de `register()` ou `compile()`, `--settings` illisible |
| 5 | erreurs de règles : une décision a `has_errors` (une règle a levé une exception, par exemple) |
| 6 | erreur d'exécution : `ClockError`, `StaleContextError`, `BackendError` (fichier d'état) |

Dans un lot, le cas le plus grave l'emporte : 6 > 3 > 5 > 1 > 0. Les codes 2
et 4 arrêtent la commande avant toute évaluation.

## Sortie reproductible

L'horloge de la commande est injectée dans le moteur ; le moteur ne lit
jamais l'heure. Avec `--now T`, chaque événement est évalué à l'instant `T`,
et les identifiants absents des événements sont dérivés de l'entrée (UUID
version 5 du numéro de ligne et du JSON canonique de l'événement). La même
entrée et la même politique donnent alors la même sortie, **sauf
`trace_id`**, un UUID aléatoire par contrat de sinmonto ; `--omit-trace-id`
le retire :

```bash
sinmonto eval policy.py events.jsonl --batch --now 1767225600 --omit-trace-id > expected.jsonl
```

Sans `--now`, l'horloge est celle du système, et elle ne recule jamais.

## État entre deux appels

```bash
sinmonto eval examples/policies/iot_overheat.py examples/events/reading.json --state state.db
```

Avec `--state FICHIER`, les contextes des entités sont gardés dans ce fichier
SQLite (sinmonto-sqlite) d'un appel à l'autre ; `--namespace NOM` sépare des
locataires dans un même fichier. Les faits ne sont pas gardés. Avant chaque
événement, l'horloge est empêchée de passer sous l'instant du dernier
contexte enregistré de l'entité. Un `--now` antérieur à ce contexte fait
lever `ClockError` par le moteur (code 6), comme l'exige son contrat.

## Politiques

La même convention que [sinmonto-mcp](../sinmonto-mcp/) : un fichier Python
qui définit `register(engine, settings)` ; `--settings FICHIER` donne l'objet
JSON passé en `settings` (`{}` par défaut). La commande appelle `register`,
puis `compile()`. Ce qu'une politique ou une règle affiche part sur la
sortie d'erreur, jamais dans la sortie.

Une politique du garde sinmonto-mcp peut donc être testée avec
`sinmonto eval` (avec sinmonto-mcp installé pour ses fonctions d'aide) :
donnez-lui des événements de la forme des appels d'outils du garde,
`{"entity_id": "...", "fact": {"type": "mcp.tool_call", "payload":
{"tool": "write_file", "arguments": {...}, "arg.path": "...", ...}}}`.
Les événements de verdict du garde ne sont pas simulés.

## Depuis un script shell ou une CI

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
  *) echo "gate: error, exit code $status" ;;
esac
exit "$status"
```

## Depuis un autre langage

Tout langage qui sait lancer un processus et lire des lignes peut utiliser
la commande. [`examples/node/stream.mjs`](examples/node/stream.mjs) envoie
des relevés de capteur à `sinmonto eval --batch` et lit une décision par
ligne :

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
               [--fail-on EFFECT_TYPE ...] [--decimal] [--omit-trace-id]
sinmonto --version
```

`INPUT` est un fichier, ou `-` (par défaut) pour l'entrée standard.
`sinmonto --help` et `sinmonto eval --help` décrivent chaque option et les
codes de sortie.

## Modèle de menace

- **La politique est du code** : la commande l'importe et l'exécute avec vos
  droits, comme un script. Ne chargez jamais une politique en laquelle vous
  n'avez pas confiance.
- **Les événements sont de la donnée** : lus comme du JSON strict, vérifiés,
  jamais évalués. Une règle qui reçoit des événements d'une source non
  fiable doit traiter leurs valeurs comme hostiles.
- La sortie et le fichier `--state` contiennent des valeurs des événements et
  des contextes : protégez-les comme des données de l'application.

Voir [`SECURITY.md`](SECURITY.md).

## Limites de la 0.1

- Les règles s'écrivent en Python ; les règles déclaratives (YAML, JSON) ne
  font pas partie de cette version.
- Pas de service HTTP : la commande évalue puis s'arrête.
- Seul le contexte de l'entité racine figure dans la sortie.
- `--state` garde les contextes, pas les faits.

## Tests

Les tests lancent la vraie commande en sous-processus : `check`, `eval`
depuis un fichier et depuis l'entrée standard, sorties JSON et texte, mode
lot avec lignes d'erreur, chaque code de sortie et leur priorité,
`--fail-on`, sortie identique octet par octet avec `--now` et
`--omit-trace-id`, état gardé entre deux appels avec SQLite (et perdu sans),
les quatre exemples de domaines, le script shell ci-dessus, le programme
Node.js ci-dessus (en CI), et une politique de sinmonto-mcp évaluée par la
commande. Un test vérifie que la commande n'importe que des noms publics de
sinmonto.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées.
- Sécurité : voir [`SECURITY.md`](SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'en accorde pas l'usage.
