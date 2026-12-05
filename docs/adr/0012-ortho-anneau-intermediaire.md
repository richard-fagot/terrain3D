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

## Conséquences
Le rendu doit échantillonner `mid_ortho` dans l'anneau (travail du module viewshed, hors de cet
ADR) ; sans elle, comportement antérieur.
