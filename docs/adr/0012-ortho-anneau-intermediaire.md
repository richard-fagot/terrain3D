# ADR 0012 — Ortho basse résolution sur l'anneau intermédiaire

**Statut** : accepté

## Contexte
Les vues humaines (ADR 0011) n'ont de texture que dans la zone (40–300 m). Au-delà, l'anneau
intermédiaire (MNT/MNS 5 m, 2 km de rayon) était rendu en teinte unie : plaine sans champs,
routes ni villages.

## Décision
- `acquire(..., with_mid_ortho=True, mid_ortho_resolution=2.0)` télécharge l'ortho de l'emprise
  de l'anneau (`bbox.buffer(mid_radius_m)`, la même que le MNT intermédiaire) et la range dans
  `TerrainScene.mid_ortho` (RGB uint8, domaine). Actif seulement si `mid_radius_m > 0` et
  `with_ortho`.
- Même fournisseur (`GeoplateformeOrthoProvider`) et même couche que l'ortho de la zone, lue dans
  `data/sources.json` (besoin `ortho`) ; mêmes cache disque (clé bbox+couche+résolution), retry et
  repli Ortho-Express si > 10 % de pixels vides (consigné dans `Raster.provenance`).
- **Résolution 2 m** : 4,2 km de côté pour la zone test = 2100 × 2100 px (≈ 4 tuiles WMS de
  ≤ 2048 px). Le côté est plafonné à 2500 px (`MID_ORTHO_MAX_SIDE_PX`) : la résolution est
  dégradée au besoin (zone de 1 km + anneau 2 km -> 6 km, 2,4 m). 4 m reste possible via le paramètre
  (`PipelineOptions.mid_ortho_resolution_m`).
- Échec (réseau, service) : avertissement, `mid_ortho=None`, pas d'échec global.
- Cache de scène : `mid_ortho` sérialisé dans le `.npz` (sans pickle) ; `CACHE_VERSION` = 3 ;
  `with_mid_ortho` et `mid_ortho_resolution_m` entrent dans `scene_key`.
- Correctif connexe : `view_el_min_deg`, `view_el_max_deg`, `view_margin_deg` ne comptent plus
  pour la clé de génération de l'UI (`PipelineOptions.for_generation()`), seulement pour la clé
  d'analyse.

## Coût (mesures)
| Zone | Sans mid_ortho (froid) | Avec (froid) | Avec (chaud) | Cache disque ajouté |
|---|---|---|---|---|
| Zone test 200 m | 3,5 s | 9,0 s | 0,34 s | +0,7 Mo (JPEG) |
| Session utilisateur 40 × 93 m | 3,0 s | 5,8 s | 0,24 s | +0,6 Mo |

Surcoût : 3–6 s à froid, 4 requêtes WMS supplémentaires vers `data.geopf.fr`. Le `.npz` de scène
grossit d'environ 12 Mo (non compressé).

## Rendu (complément, module viewshed)
- `_terrain_color` échantillonne `mid_ortho` (bilinéaire si `ortho_bilinear`) pour tout impact
  sur une couche lointaine situé dans son emprise : la couleur et l'éclairage d'ortho
  (`ortho_light`) remplacent la teinte paysagère/hypsométrique, avec un fondu linéaire sur
  `mid_ortho_fade_m` = 300 m au bord de l'emprise. Hors emprise ou NaN (ortho flottante) :
  teinte antérieure, au pixel près (test). La perspective atmosphérique s'applique ensuite.
- Raccord zone / anneau : dans la zone, à moins de `mid_ortho_blend_m` = 15 m du bord de l'ortho
  de la zone (au plus 1/4 du petit côté), l'ortho de la zone glisse linéairement vers celle de
  l'anneau (pas de saut à 0,2 m -> 2 m, ni entre ortho « dé-toitée » et ortho brute).
- En relief « sol », l'ortho de l'anneau garde toits et arbres (2 m, effet négligeable au-delà
  de 50 m) ; aucun traitement supplémentaire.
- **Objets** (`composite_objects`, couleur seulement ; `depth`/`ids` inchangés, testé) : soleil
  du style (`NATURAL_STYLE` : 200°/45°, comme `import_blender.py`, terrain et objets ; le
  panorama d'analyse garde 315°/45°). Facteur = ambiante 0,62 + ciel 0,2·(½ + ½·n·soleil
  horizontal) + zénith 0,1·nz⁺ + diffus 0,5·(n·soleil)⁺, occlusion douce au pied (−12 %),
  brume selon la distance ; contour d'un pixel assombri (×0,72) sur la silhouette et les arêtes
  (normales à plus de ~37°). En contre-jour (secteur sud), la face vue reste lisible (≈ 0,63 ×
  la couleur de l'objet).
- Coût mesuré (session utilisateur, `vueterrain run --heatmap`, scène en cache) : 19,6 s avant,
  19,3 s après (bruit) ; vue 2000 × 1000 : 2,7 s -> 2,5–2,9 s.

## Conséquences
Plaine texturée (champs, bois, routes) jusqu'à ~2 km dans les vues humaines ; au-delà, relief
hypsométrique brumeux inchangé. Sans `mid_ortho`, comportement antérieur.
