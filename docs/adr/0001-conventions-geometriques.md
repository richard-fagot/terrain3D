# ADR 0001 — Conventions géométriques et interfaces du domaine

**Statut** : accepté (phase 0)

## Contexte
Plusieurs sous-agents développent en parallèle acquisition, maillage et rendu panoramique.
Une ambiguïté sur les axes, l'origine des azimuts ou la représentation du nodata
produirait des bugs silencieux (panorama miroir, décalage d'un demi-pixel, etc.).

## Options
1. Utiliser directement `rasterio.Affine` / objets rasterio dans tout le code.
2. Définir un domaine pur (`numpy` seul) avec ses propres types minimaux.

## Décision
Option 2 : `vueterrain.domain` (dataclasses + `Protocol`), sans I/O ni dépendance lourde.
- CRS de travail : EPSG:2154 ; altitudes NGF-IGN69 ; repère local centré sur la bbox pour les maillages.
- `Raster` nord-en-haut, `GeoTransform(x0, y0, res)` (convertible en Affine), nodata = NaN.
- Azimut horaire depuis le nord ; panorama équirectangulaire, colonne 0 = nord, ligne 0 = haut.
- Buffers panoramiques : `depth` (+inf ciel), `ids` (`SurfaceClass`, objets à partir de 100), `color`.
- Secteur d'intérêt : poids 1 dans l'arc, `0.5(1+cos(πd/30°))` jusqu'à 30° au-delà, 0 ensuite.

## Conséquences
- Les modules I/O convertissent vers/depuis rasterio à leur frontière.
- Les tests du domaine verrouillent ces conventions (`tests/test_domain.py`).
