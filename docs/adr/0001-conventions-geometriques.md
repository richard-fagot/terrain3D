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

## Amendement (phase 4) — nord du quadrillage et nord vrai
- « Nord » = **nord du quadrillage Lambert-93** (axe +Y d'EPSG:2154), pour tous les azimuts
  internes : panoramas (colonne 0), horizons et CSV, secteurs d'intérêt, rotations d'objets.
- Le nord géographique (vrai) en diffère de la convergence des méridiens γ
  (γ = n·(λ − 3°), n ≈ 0,7256) : −1,34° au point test, ≈ −5,4° à la pointe bretonne, ≈ +3,4° en
  Alsace. Convention : **azimut vrai = azimut quadrillage + γ**.
- Conversions : `vueterrain.viewshed.grid_to_true_azimuth(az, x, y)` et
  `true_to_grid_azimuth(az, x, y)` (pyproj, différence finie sur le méridien). Toute donnée
  externe en nord vrai (cap `view:azimuth` Panoramax, boussole, secteur saisi en nord vrai par
  l'utilisateur) est convertie à la frontière ; γ est indiqué dans le CSV d'horizon, les
  images et le rapport.
