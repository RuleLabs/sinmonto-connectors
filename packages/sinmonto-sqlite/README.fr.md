# sinmonto-sqlite

*[English version](./README.md)*

Stores durables pour le moteur de décision
[sinmonto](https://github.com/RuleLabs/sinmonto), construits sur `sqlite3`
de la bibliothèque standard de Python. Aucune dépendance tierce.

- `SQLiteContextStore` : un `sinmonto.ContextStore` qui garde le dernier
  contexte de chaque entité dans un fichier SQLite ;
- `SQLiteFactStore` : un `sinmonto.FactStore` qui reprend la sémantique
  d'`InMemoryFactStore`, avec en plus une limite d'âge optionnelle ;
- `python -m sinmonto_sqlite verify` : vérifie que chaque ligne d'un
  fichier peut être relue.

Statut : 0.2.0, alpha. Python 3.11+ et `sinmonto>=0.2,<0.3`.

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
contexts = SQLiteContextStore("state.db")
facts = SQLiteFactStore("state.db", max_facts=50_000)
engine = DecisionEngine(clock=clock, context_store=contexts, fact_store=facts)

@rule(name="overheat", on="reading", condition=Field("celsius") > 80,
      emits=["ALERT"], engine=engine)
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

- **Une évaluation est enregistrée en entier ou pas du tout.** Le moteur
  enregistre les contextes d'une évaluation, cascade sur plusieurs entités
  comprise, par un seul `save_all()`. Le store contrôle toutes les versions
  et écrit tous les contextes dans une seule transaction d'écriture SQLite
  (`BEGIN IMMEDIATE`) : soit tous sont enregistrés, soit aucun, et
  `StaleContextError` nomme l'entité dont la version a été prise avant. Entre
  threads, et entre processus qui partagent le fichier, deux évaluations
  parties des mêmes versions ne peuvent pas réussir toutes les deux. Testé
  avec des threads et avec plusieurs processus en concurrence sur le même
  fichier.
- **Les faits forment un journal.** Comme avec les stores mémoire, le moteur
  ajoute les faits de chaque étape d'une cascade avant de l'évaluer ; ils ne
  font pas partie de la transaction ci-dessus. Le fait d'une évaluation qui
  échoue ensuite reste enregistré : le store de faits garde ce qui s'est
  passé, le store de contextes ce qui a été décidé. Évaluer de nouveau le
  même signal ajoute de nouveau le même `fact_id`, ce qui met le fait à jour
  sans doublon.
- **Tout l'univers de valeurs de sinmonto, relu à l'identique.** Toute
  valeur qu'acceptent un `FrozenContext` ou un `Fact` est enregistrée puis
  relue égale, type compris : un `tuple` reste un `tuple`,
  `Decimal("1.20")` garde son exposant, un `datetime` garde son décalage
  UTC, une `date`, un `UUID` et des `bytes` gardent leur type, un ensemble
  reste un ensemble (le moteur redonne un `set` à vos règles), un
  `frozenset` reste un `frozenset`, l'ordre des clés est conservé. Rien de
  ce que le moteur a accepté n'est refusé à l'enregistrement.
- **Une valeur, un seul texte enregistré.** Les valeurs sont enregistrées
  dans le texte canonique de `sinmonto.codec` (format 1), et les
  horodatages en texte décimal canonique : la même valeur donne les mêmes
  octets dans tout processus, quels que soient `PYTHONHASHSEED` et le
  contexte décimal du thread (sa précision, son arrondi ou la casse de sa
  lettre d'exposant ne changent rien).
- **Identifiants conservés exactement.** Identifiants d'entité, types de
  faits et espaces de noms sont comparés point de code par point de code :
  ni passage en minuscules, ni normalisation Unicode, ni suppression
  d'espaces ; un NUL et un demi-caractère de substitution (*lone
  surrogate*) sont conservés. Un texte sans forme UTF-8 (un demi-caractère
  de substitution) est enregistré comme le BLOB de ses octets
  `surrogatepass`, qui n'égale jamais une clé texte.
- **Aucun code exécuté à la lecture.** Les valeurs sont stockées en texte
  JSON, jamais avec `pickle`. Lire une base n'exécute que `json.loads` et les
  constructeurs de l'univers de valeurs.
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
  jamais enveloppée. Une ligne enregistrée qui ne peut pas être relue lève
  `BackendError` : le message nomme la ligne, jamais ses valeurs, et la
  ligne n'est jamais ignorée en silence, si bien qu'un `query()` ne rend
  jamais une réponse partielle.
- **Mêmes décisions qu'avec les stores mémoire.** La suite de conformité
  fait tourner une cascade sur trois entités avec ces stores et avec les
  stores mémoire de sinmonto, puis compare chaque décision (sa trace et son
  `trace_id` compris), chaque contexte enregistré et chaque fait ajouté ; le
  store SQLite est fermé puis rouvert à mi-parcours.

La même suite de conformité tourne sur les stores mémoire de sinmonto et sur
ces stores ; elle vit dans le dépôt (`conformance/`) et servira aux futurs
adaptateurs.

## Vérifier un fichier de base

```bash
python -m sinmonto_sqlite verify state.db
```

Lit chaque ligne du fichier, sans rien écrire, et affiche une ligne par
ligne enregistrée qui ne peut pas être relue : table, espace de noms, clé
et raison. Code de sortie : 0 si chaque ligne peut être relue, 1 sinon, 2 si
le fichier ne peut pas être vérifié (absent, pas une base sinmonto-sqlite,
ou écrit par une version plus récente). Depuis Python,
`sinmonto_sqlite.verify(path)` rend un tuple d'`UnreadableRow(table,
namespace, key, reason)`, vide quand chaque ligne peut être relue.

Lancez-le après une mise à jour depuis la 0.1 et après toute modification du
fichier faite en dehors des stores.

## Mise à jour depuis la 0.1

Le format du fichier ne change pas (`SCHEMA_VERSION` 1, valeurs au
format 1) : la 0.2 ouvre tel quel un fichier écrit par la 0.1, sans étape de
migration. Un décimal écrit par la 0.1 avec un exposant en minuscule
(`1e+3`, depuis un thread dont le contexte décimal avait `capitals=0`) est
relu comme `Decimal("1E+3")`.

sinmonto 0.2 refuse quelques valeurs que la 0.1 acceptait : un horodatage
`NaN` ou infini, un `NaN` dans un ensemble ou en clé de mapping, un
identifiant d'entité vide, une version 0, un entier de plus de 2000 bits,
des conteneurs imbriqués sur plus de 100 niveaux. Une ligne qui en contient
une est signalée par `verify`, et la lire lève `BackendError` tant qu'elle
n'est pas corrigée ou supprimée. Un fichier est lu par la version qui l'a
écrit ou par une plus récente : la 0.1 ne lit pas les valeurs que seule la
0.2 écrit (dates, datetimes, identifiants sans forme UTF-8).

## Rétention

| Store | Par défaut | Options |
|---|---|---|
| `SQLiteFactStore` | au plus 100 000 faits (comme `InMemoryFactStore`), pas de limite d'âge | `max_facts=None` pour aucune limite ; `max_age=Decimal(...)` avec `clock=` |
| `SQLiteContextStore` | une ligne par entité (son dernier contexte), sans plafond ni éviction | aucune |

- `max_facts` : quand un nouveau `fact_id` dépasse la limite, les faits les
  plus anciens sont supprimés dans la même transaction. Le compte se fait par
  espace de noms et il est recalculé à chaque ouverture d'un store : les
  lignes supprimées en dehors du store sont prises en compte.
- `max_age` : dans l'unité de `Fact.timestamp`. Un fait plus ancien que
  `clock.now() - max_age` n'est jamais rendu et il est supprimé au prochain
  `append()`. La différence est calculée exactement, quelle que soit la
  précision du contexte décimal du thread. Une horloge est obligatoire (le
  temps est injecté, jamais lu par le store).
- Les contextes ne sont jamais évincés : évincer un contexte ferait
  repartir l'entité à la version 1 et remettrait son état à zéro sans le
  dire. Le contrat `ContextStore` garde le dernier contexte de chaque
  entité, pas son historique ; l'historique est dans les faits.

## Versions

Une version de contexte est un entier de 1 à 2**63 - 1, l'étendue d'un
entier SQLite. Enregistrer une version plus grande lève `BackendError` et
n'écrit rien. À une évaluation par microseconde, une entité atteint cette
borne au bout de 292 000 ans.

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
  `BackendError` (un nombre fini, 0 ou plus).
- `journal_mode` : `"wal"` (défaut) ou `"delete"`.
- Les deux stores ont `close()` et s'utilisent avec `with`.

## Le fichier

- Un fichier de base créé par un store n'est lisible et modifiable que par
  son propriétaire (mode `0600` sur les systèmes POSIX) ; SQLite donne les
  mêmes permissions à ses fichiers `-wal` et `-shm`. Un fichier existant
  garde ses permissions.
- Le fichier n'est pas chiffré : qui peut le lire lit les valeurs. Le
  chiffrement au repos revient au disque ou au système de fichiers (un
  volume chiffré, par exemple).
- Gardez le fichier sur un disque local. L'atomicité entre processus repose
  sur les verrous de fichier de SQLite, que les systèmes de fichiers réseau
  (NFS, SMB) n'assurent pas de façon fiable ; le mode WAL n'y fonctionne pas
  du tout.
- Coût de chaque opération : `get_latest()`, et `save_all()` pour chaque
  contexte, une recherche par clé primaire ; `append()`, une écriture par
  l'index unique de `fact_id`, plus la suppression des faits expirés ou en
  trop ; `get()`, une recherche par `fact_id` ; `query()`, un parcours des
  faits de l'entité dans l'ordre d'insertion par l'index
  `(namespace, entity_id, seq)`, les bornes de temps étant vérifiées sur
  chacun de ces faits.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées.
- Sécurité : voir [`SECURITY.md`](../../SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'en accorde pas l'usage.
