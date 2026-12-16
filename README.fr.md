# sinmonto-connectors

*[English version](./README.md)*

Connecteurs et outils open source pour le moteur de décision
[sinmonto](https://github.com/RuleLabs/sinmonto). Ce dépôt contient trois
distributions Python indépendantes :

| Paquet | Rôle | Dépendances |
|---|---|---|
| [`sinmonto-sqlite`](packages/sinmonto-sqlite/) | `ContextStore` et `FactStore` durables sur SQLite : contrôle de version atomique entre threads et processus, stockage typé sans `pickle`, rétention, espaces de noms | `sinmonto` seulement (`sqlite3` de la bibliothèque standard) |
| [`sinmonto-cli`](packages/sinmonto-cli/) | La commande `sinmonto` : évaluer des règles depuis un terminal, un script, une CI ou un autre langage, avec des événements et des décisions en JSON | `sinmonto` seulement ; `sinmonto-sqlite` en option |
| [`sinmonto-mcp`](packages/sinmonto-mcp/) | Un garde pour les appels d'outils des agents IA via MCP : les règles sinmonto décident `ALLOW`, `DENY` ou `REQUIRE_APPROVAL`, le garde exécute, chaque décision est journalisée avec sa trace | `sinmonto`, `mcp` (SDK officiel) ; `sinmonto-sqlite` en option |

sinmonto est un moteur de décision généraliste : agents IA, sécurité,
exploitation et IoT, e-commerce, finance et d'autres domaines. Les
connecteurs dépendent de sinmonto, jamais l'inverse ; le cœur de sinmonto
reste sans dépendance.

Tous les paquets sont des logiciels libres sous licence Apache-2.0, et le
restent.

## Installation

Chaque paquet s'installe seul depuis PyPI (Python 3.11 ou plus récent) :

```bash
pip install sinmonto-sqlite   # stores durables
pip install sinmonto-cli      # la commande sinmonto
pip install sinmonto-mcp      # le garde MCP
```

Avec [uv](https://docs.astral.sh/uv/), le garde MCP se lance aussi sans
étape d'installation séparée : `uvx sinmonto-mcp --config /chemin/absolu/guard.toml`.
Le README de chaque paquet contient un démarrage rapide.

Essayer sinmonto dans le navigateur, sans rien installer :
[sinmonto.pages.dev](https://sinmonto.pages.dev/).

## Organisation

```text
packages/sinmonto-sqlite/   les stores SQLite, leur README et leurs tests
packages/sinmonto-cli/      la commande sinmonto, exemples, README et tests
packages/sinmonto-mcp/      le garde MCP, politiques d'exemple, README et tests
conformance/                suite de conformité partagée pour les implémentations
                            de ContextStore / FactStore (non distribuée)
```

## Lancer les tests

Depuis un clone, avec Python 3.11 ou plus récent :

```bash
python -m venv .venv && . .venv/bin/activate
pip install "sinmonto>=0.2,<0.3" ./packages/sinmonto-sqlite "./packages/sinmonto-mcp[sqlite]" ./packages/sinmonto-cli
cd packages/sinmonto-sqlite/tests && python -m unittest && cd -
cd packages/sinmonto-mcp/tests && python -m unittest && cd -
cd packages/sinmonto-cli/tests && python -m unittest && cd -
```

Les tests n'utilisent que `unittest` de la bibliothèque standard.

## Projet

- Licence : Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs et questions : issues GitHub. Les contributions de code ne sont pas
  acceptées ; voir [`CONTRIBUTING.md`](CONTRIBUTING.md).
- Modifications : voir [`CHANGELOG.fr.md`](CHANGELOG.fr.md).
- Sécurité : voir [`SECURITY.md`](SECURITY.md).
- « sinmonto » est le nom du projet ; la licence n'en accorde pas l'usage.
