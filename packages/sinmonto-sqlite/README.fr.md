# sinmonto-sqlite

*[English version](./README.md)*

Stores durables pour le moteur de décision
[sinmonto](https://github.com/RuleLabs/sinmonto), construits sur `sqlite3`
de la bibliothèque standard de Python. Aucune dépendance tierce.

- `SQLiteContextStore` : un `sinmonto.ContextStore` qui garde le dernier
  contexte de chaque entité dans un fichier SQLite ;
- `SQLiteFactStore` : un `sinmonto.FactStore` qui reprend la sémantique
  d'`InMemoryFactStore`, avec en plus une limite d'âge optionnelle.

Statut : 0.1.0, alpha. Python 3.11+ et `sinmonto>=0.1.0,<0.2`.

## Installation

```bash
pip install sinmonto-sqlite
```

## Utilisation

```python
from decimal import Decimal
from uuid import uuid4

from sinmonto import DecisionEngine, Effect, Fact, Field, ManualClock, Signal, rule
from sinmonto_sqlite import SQLiteContextStore, SQLiteFactStore

clock = ManualClock(Decimal("1767225600"))
engine = DecisionEngine(
    clock=clock,
    context_store=SQLiteContextStore("state.db"),
    fact_store=SQLiteFactStore("state.db", max_facts=50_000),
)

@rule(name="overheat", condition=Field("celsius") > 80, engine=engine)
def overheat(ctx, fact):
    alerts = ctx.get("alerts", 0) + 1
    return [Effect("ALERT", {"alerts": alerts}, "overheat"), {"alerts": alerts}]

engine.compile()
reading = Fact(uuid4(), "sensor-12", "reading", {"celsius": 91}, clock.now())
decision = engine.evaluate(Signal(uuid4(), reading, "reading", clock.now()))
```

Arrêtez le processus puis relancez-le : le contexte de `sensor-12` (ici
`alerts`) et ses faits sont relus depuis `state.db`.

Les deux stores peuvent partager un même fichier, qui peut aussi contenir
d'autres tables de votre application (sinmonto-sqlite ne crée que des tables
préfixées par `sinmonto_`).

## Ce qui est garanti (et testé)

- **Contrôle de version atomique.** `save()` compare la version et écrit
  dans une seule transaction d'écriture SQLite (`BEGIN IMMEDIATE`). Entre
  threads, et entre processus qui partagent le fichier, deux sauvegardes de
  la même version ne peuvent pas réussir toutes les deux : l'une gagne,
  l'autre lève `StaleContextError`. Testé avec des threads et avec plusieurs
  processus en concurrence sur le même fichier.
- **Fidélité des types.** Un contexte ou un fait relu est égal à celui
  enregistré, types compris : un `tuple` reste un `tuple`,
  `Decimal("1.20")` reste `Decimal("1.20")`, un ensemble reste un ensemble
  (le moteur redonne un `set` à vos règles), un `frozenset` reste un
  `frozenset`, l'ordre des clés est conservé.
- **Aucun code exécuté à la lecture.** Les valeurs sont stockées en JSON
  typé, jamais avec `pickle`. Lire une base n'exécute que `json.loads` et les
  constructeurs des types acceptés.
- **Sémantique d'`InMemoryFactStore`.** Ajouter de nouveau un `fact_id`
  connu met le fait à jour sans doublon et garde sa position ; `query()`
  rend les faits dans l'ordre d'insertion, bornes `since` et `until`
  incluses, comparées exactement en `Decimal`. Chaque `query()` est une seule
  requête SQL : elle voit un état cohérent, même pendant des ajouts
  concurrents.
- **Erreurs.** Toute erreur `sqlite3` devient `sinmonto.BackendError`,
  avec l'erreur d'origine en `__cause__` (testé avec un verrou tenu par une
  autre connexion, un fichier qui n'est pas une base, une ligne corrompue,
  un dossier absent et des tables supprimées). `StaleContextError` n'est
  jamais enveloppée.

La même suite de conformité tourne sur les stores mémoire de sinmonto et sur
ces stores ; elle vit dans le dépôt (`conformance/`) et servira aux futurs
adaptateurs.

## Types acceptés

Dans les payloads de faits, les valeurs de contexte et les tuples de
causalité : `None`, `bool`, `int`, `float` (NaN et infinis compris), `str`,
`bytes`, `decimal.Decimal`, `uuid.UUID`, `list`, `tuple`, `dict` (tout
mapping ; clés de n'importe quel type accepté et hachable), `set`,
`frozenset`. La liste est disponible dans `sinmonto_sqlite.SUPPORTED_TYPES`.

Tout autre type est refusé **à l'écriture** par
`sinmonto_sqlite.UnsupportedValueError` (une `BackendError` et une
`TypeError`) : `datetime`, `IntEnum`, `namedtuple`, sous-classes de `str`,
vos propres classes, entiers trop grands pour être relus. Rien n'est écrit
dans ce cas. Le message donne le chemin et le type, jamais la valeur.

Cette liste est plus étroite que ce qu'acceptent les stores mémoire (qui
gardent n'importe quel objet). Avec les stores SQLite, une règle qui place un
`datetime` dans le contexte fait lever `UnsupportedValueError` par
`evaluate()` au moment de l'enregistrement du contexte ; comme
`StaleContextError`, l'erreur remonte à l'appelant quelle que soit la
politique d'erreur des règles, et les hops déjà committés d'une cascade le
restent (une cascade n'est pas une transaction, voir `docs/core-spec.md` de
sinmonto). Stockez les instants en `Decimal` et les énumérations par leur
valeur.

## Rétention

| Store | Par défaut | Options |
|---|---|---|
| `SQLiteFactStore` | au plus 100 000 faits (comme `InMemoryFactStore`), pas de limite d'âge | `max_facts=None` pour aucune limite ; `max_age=Decimal(...)` avec `clock=` |
| `SQLiteContextStore` | une ligne par entité (son dernier contexte), sans plafond ni éviction | aucune |

- `max_facts` : quand un nouveau `fact_id` dépasse la limite, les faits les
  plus anciens sont supprimés dans la même transaction. Le compte se fait par
  espace de noms.
- `max_age` : dans l'unité de `Fact.timestamp`. Un fait plus ancien que
  `clock.now() - max_age` n'est jamais rendu et il est supprimé au prochain
  `append()`. Une horloge est obligatoire (le temps est injecté, jamais lu
  par le store).
- Les contextes ne sont pas évincés : évincer un contexte ferait repartir
  l'entité à la version 1 et remettrait son état à zéro sans le dire.
  Prévoyez la taille du fichier en conséquence.

## Espaces de noms

`namespace="tenant-a"` isole les entités et les faits de plusieurs
locataires dans un même fichier : même `entity_id` ou même `fact_id`, données
et versions séparées. L'espace par défaut est `""`.

## Options

```python
SQLiteContextStore(path, *, namespace="", busy_timeout=5.0, journal_mode="wal")
SQLiteFactStore(path, *, namespace="", max_facts=100_000, max_age=None, clock=None,
                busy_timeout=5.0, journal_mode="wal")
```

- `busy_timeout` : secondes d'attente du verrou d'écriture avant
  `BackendError`.
- `journal_mode` : `"wal"` (défaut) ou `"delete"`. WAL ne fonctionne pas
  sur un système de fichiers réseau ; gardez le fichier sur un disque local.
- Les deux stores ont `close()` et s'utilisent avec `with`.

## Limites

- Seul le dernier contexte de chaque entité est gardé, pas son historique.
- Pas de chiffrement au repos : protégez le fichier par les permissions du
  système de fichiers.
- Les performances n'ont pas été mesurées ; aucun chiffre n'est promis.
- Un fait dont l'horodatage vaut `NaN` est enregistré mais n'est jamais
  retenu par une borne `since` ou `until`, et n'expire jamais.
- Le format de la base est versionné (`SCHEMA_VERSION`) ; un fichier écrit
  par une version plus récente est refusé, jamais réinterprété.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées.
- Sécurité : voir [`SECURITY.md`](../../SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'en accorde pas l'usage.
