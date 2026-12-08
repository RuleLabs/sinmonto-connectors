# Politique de sécurité

*[English version](./SECURITY.md)*

## Versions prises en charge

| Paquet | Version | Prise en charge |
|---|---|---|
| `sinmonto-sqlite` | 0.1.x | Oui |
| `sinmonto-mcp` | 0.1.x | Oui |
| `sinmonto-cli` | 0.1.x | Oui |

## Signaler une vulnérabilité

Signalez une vulnérabilité de façon privée par le signalement privé de
vulnérabilités de GitHub : dans l'onglet **Security** du dépôt, choisissez
**Report a vulnerability**.

Ne signalez pas une vulnérabilité dans une issue, une pull request ou une
discussion publique.

Un signalement utile donne le paquet et sa version, le problème et son
impact, la plus petite configuration qui le reproduit, la version de Python
et la plateforme.

## À quoi s'attendre

Le projet a un seul mainteneur. Les signalements sont traités au mieux, sans
délai de réponse garanti. Une vulnérabilité confirmée est corrigée dans une
version `0.1.n` et décrite dans un avis de sécurité GitHub.

## Périmètre

- `sinmonto-sqlite` : les stores et leur encodage. La protection du fichier
  de base de données (permissions, chiffrement au repos, sauvegardes) est à
  la charge de l'application.
- `sinmonto-mcp` : le garde, dans le cadre de son modèle de menace (voir
  [`packages/sinmonto-mcp/SECURITY.md`](packages/sinmonto-mcp/SECURITY.md)).
  C'est une couche de politique, pas un bac à sable. Une politique qui
  autorise un appel dangereux est un problème de politique, pas une
  vulnérabilité du garde ; un appel qui contourne une politique qui aurait dû
  le refuser entre dans le périmètre.

- `sinmonto-cli` : la commande, dans le cadre de son modèle de menace (voir
  [`packages/sinmonto-cli/SECURITY.md`](packages/sinmonto-cli/SECURITY.md)) :
  la politique est du code exécuté comme un script, les événements sont de
  la donnée jamais évaluée.

Les politiques et les actions des règles sont du code applicatif, exécuté
dans le même processus sans bac à sable : évaluer des règles venant d'une
source non fiable sort de ce périmètre. Les vulnérabilités du cœur de
sinmonto se signalent sur le dépôt de sinmonto.
