# Plan VueTerrain

Légende statut : ⬜ à faire · 🟡 en cours · ✅ terminé (gate passé) · ⛔ bloqué

| Phase | Objectif | Agent(s) | Livrables | Critère de sortie (gate) | Statut |
|---|---|---|---|---|---|
| 0 | Squelette uv, conventions, `domain/`, CI locale | orchestrateur | `pyproject.toml`, `CLAUDE.md`, `domain/*`, ADR 0001, agents | pytest/ruff/mypy verts, interfaces relues | ✅ |
| 1 | Reconnaissance des sources réelles | geodata-scout | `data/sources.json`, ADR 0002, 1 tuile/couche | sources.json + ADR + tuiles téléchargées | ✅ |
| 2a | Moteur panorama + tests analytiques (synthétique) | viewshed-architect | `horizon/`, `viewshed/` (rendu, métriques), ADR moteur + score | 4 tests de référence §4 verts | ✅ |
| 2b | Acquisition complète (cache, replis, trous) | acquisition-dev | `acquisition/` + tests | zone test téléchargée, trous détectés, cache efficace | ✅ |
| 3 | Terrain 3D texturé + exports | terrain-dev | `terrain/`, `export/`, script Blender | GLB ouvert par Blender ET F3D (capture CLI) | ✅ |
| 4 | Horizon lointain + rendu réel + métriques + heatmap | viewshed-architect | panorama réel, CSV horizon, heatmap | panorama réel produit, horizon cohérent (Panoramax si dispo) | ✅ |
| 5 | UI Streamlit + CLI | ui-dev | `app/`, `cli.py` | parcours complet sans code | ✅ |
| 6 | Documentation et attributions | docs-writer | README, guide, attributions | README installation en 3 commandes | ✅ |
| 7 | Revue finale | reviewer | rapport de revue | aucun point bloquant | ✅ |

Après chaque phase : test-runner → reviewer → corrections → mise à jour de ce fichier et de CLAUDE.md.

## Journal
- Phase 0 : environnement cloud `terrain3d` créé (accès data.geopf.fr, Panoramax, Copernicus, OSM).
  Bbox test fixée (CLAUDE.md). 7 tests domaine verts.
- Phase 1 : gate refusé (faux nodata interpolés par le WMS, CRS GeoTIFF non reconnu, dalle
  Copernicus fausse à l'ouest, découverte partiellement en dur, échantillons hors grille native).
  Renvoyé au geodata-scout.
- Phase 2a : gate validé (reviewer : 0 bloquant, 0 important). Moteur = lancer de rayons numpy
  (ADR 0003, pyvista hors écran indisponible dans le conteneur), score (ADR 0004).
  Domaine : `ImpactParams.horizon_saturation_deg` + validation, `min_distance_m: ArrayLike`,
  `PanoramaRenderer.composite_objects`.

- Phase 1 : gate validé à la 2e revue. Corrigé par l'orchestrateur : inversion row/col de
  l'échantillon Copernicus, `.gitattributes`. Réserves reportées en 2b (voir ci-dessous).

- Phase 2b : gate refusé (cache Copernicus absent → 2e lancement non hors ligne sur zones
  littorales/frontalières ; erreur GDAL fatale ; marche LiDAR/RGE ALTI de ~1,4 m). Zone test validée
  par mesures indépendantes (écart 0,0 m aux dalles officielles). **Arbitrage orchestrateur** : les
  corrections sont internes à `acquisition/` sans changement d'API ; les phases 3 et 4 démarrent en
  parallèle sur l'API `acquire()` pendant la correction. Le gate 2b reste à valider avant le gate 3/4.

- Phase 4 : gate validé (horizon contrôlé indépendamment à ±0,07° sur 4 sommets pyrénéens).
  **Arbitrage orchestrateur (point 4 de revue)** : le parcours par défaut doit reproduire le résultat
  validé → `TerrainScene.mid_dems` (domaine) + `acquire()` fournit par défaut un anneau
  intermédiaire MNS LiDAR HD à 5 m sur ~2 km (repli RGE ALTI 5 m) et `far_dem` RGE ALTI 100 km
  à 50 m (ADR 0006 → acceptée). Le MNS sur l'anneau intermédiaire répond au point 3 (haies et bois
  entre 0,1 et 2 km). Passe de finition 4 (nord Lambert-93 documenté + cap Panoramax corrigé de la
  convergence, conclusion Panoramax honnête, section « Limites et précision », lisibilité du top 5).
- Phase 2b : gate validé à la 2e revue (Lille rejoué hors ligne : sorties identiques à l'octet,
  0 tentative ; raccord LiDAR/RGE : saut max 0,18 m). Reste : Panoramax (boucle de candidats,
  option désactivée par défaut) + anneau `mid_dems` et far 100 km → passe acquisition en cours.
- Phase 3 : gate validé (GeoTIFF = source à 0,000 m sur 2000 pts, GLB brut orienté et texturé,
  maillage manifold, erreur exacte 0,498 m). Passe de finition : `vertical_error` exact, NaN +
  décimation, tests sensibles au miroir/demi-pixel, §7.2 vs référence indépendante, perf 500 m.

- Passes de finition 2b/3/4 terminées (cascade par défaut : anneau MNS 1 m → 5 m max sur 2 km,
  far 100 km à 50 m ; Panoramax borné ; maillage : vertical_error exact, NaN, ADR 0008).
- Phase 5 : UI Streamlit + CLI + façade `pipeline.py` livrées (221 tests). Carte vérifiée en
  headless après ouverture des CDN Leaflet ; télémétrie Streamlit découverte et désactivée (ADR 0009).
- Phase 6 : 1re passe (README, GUIDE, ATTRIBUTIONS, docstrings) ; 2e passe UI/CLI faite
  (section « Hôtes réseau », installation en 3 commandes vérifiée).
- Gate 5 validé (parcours réel Playwright : 4 clics jusqu'au GLB, aucun hôte hors liste côté
  navigateur). Corrections demandées : cache de scène sans pickle (ADR 0010), clé de scène
  complète, rafraîchissement de la carte après analyse, téléchargement zip, appel
  checkip.amazonaws.com de Streamlit à supprimer (ADR 0009), mineurs UI/CLI.

- Corrections du gate 5 faites (ADR 0010, checkip supprimé) ; tests réseau 15/15.
- Phase 7 : revue finale validée, §7.1–7.6 conformes avec preuves exécutées (4 clics jusqu'au
  GLB ; altimétrie écart max 4,9 mm sur 20 points vs service IGN ; Valier/Estats/Montcalm/
  Maubermé à ≤ 0,04° d'un calcul indépendant ; abri 8,3 → 0 dans le secteur ; hôtes conformes).
  Corrections : meilleure position du secteur mise en avant (UI/CLI), commande `vueterrain ui`
  (config forcée quel que soit le dossier), centre de bbox à pleine résolution sans point de vue,
  zip limité au dernier passage, 4 attributions dans tous les exports, LICENSE MIT. 246 tests.

- Retour utilisateur (viewshed-architect, ADR 0011) : vue humaine du secteur
  (`vue_<pv>_avant/apres/diff[_s2].png`, cylindrique équidistante 0,045°/px, −20°…+25°, style
  naturel) à la place des PNG 360° et du zoom secteur ; relief « sol » (MNT) par défaut pour le
  rendu, les métriques et la heatmap, exclusion sursol conservée sur le MNS ; anneau intermédiaire
  en MNT en mode sol. API : `run_analysis(relief=, view_el_min_deg=, view_el_max_deg=,
  view_margin_deg=, view_res_deg=)`, `PipelineOptions(relief=, view_*)`. Branchement UI/CLI
  détaillé : passe ui-dev.

## Dette reportée (mineurs de revue)
- Phase 7 : bande de texture de 0,3 m étirée au bord ouest (emprise maillage > ortho) ; liste
  « Carte de chaleur pour l'objet » qui ne s'ouvre parfois qu'au second clic (réexécution).
- Phase 2b (acquisition-dev) : règle nodata différenciée (LiDAR natif : égalité exacte -9999, pas de
  seuil -10 m ; RGE ALTI : seuil + dilatation ceil(rés. source / rés. demandée), rés. source via le
  WFS qualité) et ADR 0002 corrigée en conséquence ; TileMatrixSet `PM_0_19` lu des capacités ;
  marge res/2 autour de la grille alignée ; résolution far_dem 1/5/25 m.
- Phase 4 (viewshed-architect) : resserrer la tolérance du test cône (0,025°) et ajouter une
  assertion ±0,15° sur l'emprise ; départager les ex æquo du top 5 de la heatmap ; exclusion
  sursol sur toute l'emprise (pas 9 points) ; garde-fou de benchmark plus serré + terrain précisé
  dans l'ADR 0003 ; avertir si point de vue hors grille ; attributions dans CSV/PNG d'horizon ;
  trancher `ImpactParams.sector_falloff_deg` (défaut UI des secteurs).

## Évolution post-livraison (retour utilisateur)
- Vue « humaine » du secteur (projection cylindrique, champ vertical paramétrable −20°/+25°)
  remplaçant le 360° statique et le zoom secteur ; relief « sol nu » par défaut, sursol conservé
  pour l'exclusion heatmap (ADR 0011). Réglages UI « Vue et relief » et options CLI.
- Ortho 2 m de l'anneau intermédiaire (ADR 0012) plaquée dans les vues ; objets ombrés.
- Contre-revue (mineurs) : tour complet détecté par `az_span_deg` (`is_full_turn`, pas non
  diviseur de 360°) ; provenance de `metadata.json` mise à jour par `analyze` (scène réacquise,
  celle de la génération dans `provenance_generation`) ; libellés d'objets bornés dans l'image ;
  doublon « œil/oeil » du titre ; ADR 0011 : remplissage du sol nu et grain `ground_detail`.
- Fond satellite pour placer : sélecteur de fond sur la carte (Plan IGN / Satellite — photo
  aérienne IGN, même couche WMTS que l'ancien « Orthophoto IGN » / OpenStreetMap), choix conservé
  aux reruns Streamlit ; zoom jusqu'à 21 (tuiles agrandies au-delà du natif 19).
- Placement précis : zoom 22 (≈ 3 cm/pixel) ; calque « Grille Lambert-93 » à pas adaptatif
  (0,5 m à 5 km) et encart des coordonnées L93 sous la souris (projection Lambert-93 en JS,
  vérifiée contre pyproj) ; en mode Objet, aperçu transparent de l'emprise qui suit la souris et
  plus de bulle « Zone A × B » en modes de pose (`app/maptools.py`).
- Altitude des objets harmonisée : minimum du MNT sur l'emprise partout (vues, score, carte de
  chaleur, exports) — addendum ADR 0008.
