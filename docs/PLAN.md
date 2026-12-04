# Plan VueTerrain

Légende statut : ⬜ à faire · 🟡 en cours · ✅ terminé (gate passé) · ⛔ bloqué

| Phase | Objectif | Agent(s) | Livrables | Critère de sortie (gate) | Statut |
|---|---|---|---|---|---|
| 0 | Squelette uv, conventions, `domain/`, CI locale | orchestrateur | `pyproject.toml`, `CLAUDE.md`, `domain/*`, ADR 0001, agents | pytest/ruff/mypy verts, interfaces relues | ✅ |
| 1 | Reconnaissance des sources réelles | geodata-scout | `data/sources.json`, ADR 0002, 1 tuile/couche | sources.json + ADR + tuiles téléchargées | 🟡 |
| 2a | Moteur panorama + tests analytiques (synthétique) | viewshed-architect | `horizon/`, `viewshed/` (rendu, métriques), ADR moteur + score | 4 tests de référence §4 verts | 🟡 |
| 2b | Acquisition complète (cache, replis, trous) | acquisition-dev | `acquisition/` + tests | zone test téléchargée, trous détectés, cache efficace | ⬜ |
| 3 | Terrain 3D texturé + exports | terrain-dev | `terrain/`, `export/`, script Blender | GLB ouvert par Blender ET F3D (capture CLI) | ⬜ |
| 4 | Horizon lointain + rendu réel + métriques + heatmap | viewshed-architect | panorama réel, CSV horizon, heatmap | panorama réel produit, horizon cohérent (Panoramax si dispo) | ⬜ |
| 5 | UI Streamlit + CLI | ui-dev | `app/`, `cli.py` | parcours complet sans code | ⬜ |
| 6 | Documentation et attributions | docs-writer | README, guide, attributions | README installation en 3 commandes | ⬜ |
| 7 | Revue finale | reviewer | rapport de revue | aucun point bloquant | ⬜ |

Après chaque phase : test-runner → reviewer → corrections → mise à jour de ce fichier et de CLAUDE.md.

## Journal
- Phase 0 : environnement cloud `terrain3d` créé (accès data.geopf.fr, Panoramax, Copernicus, OSM).
  Bbox test fixée (CLAUDE.md). 7 tests domaine verts.
