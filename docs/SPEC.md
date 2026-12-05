# Spécification VueTerrain (référence pour tous les agents)

## 1. Objectif fonctionnel
1. Sur une carte web, l'utilisateur trace un **rectangle** = zone à modéliser en 3D.
2. L'outil télécharge **seul** l'altimétrie haute précision et l'orthophoto HD, puis génère :
   - un **maillage 3D texturé** importable dans un logiciel gratuit (Blender, MeshLab, F3D, QGIS 3D) ;
   - un **horizon lointain** (relief jusqu'à 30–50 km) autour d'un ou plusieurs points de vue.
3. L'utilisateur pose des **points de vue** (ex. terrasse, œil à 1,10 m) et des **directions d'intérêt** (ex. azimut 150°–240°).
4. Il place des **objets** (abri, cabane, poteau, portique…) : boîtes/cylindres paramétriques ou glTF/OBJ importés.
5. L'outil **mesure l'emprise visuelle** de chaque objet depuis chaque point de vue et produit une **carte de chaleur** des emplacements les moins gênants.

**Contraintes non négociables** : 100 % gratuit/open source, aucune clé API, aucun compte (Google Maps exclu). Python ≥ 3.11 avec `uv`. Intervention humaine minimale. Attributions affichées dans l'UI et dans les métadonnées d'export : « © IGN – Licence Ouverte Etalab 2.0 », © contributeurs OpenStreetMap, Panoramax CC-BY-SA.

## 2. Sources de données (à vérifier, pas à supposer)
Cible : France métropolitaine (EPSG:2154, NGF-IGN69). Géoplateforme IGN `https://data.geopf.fr/`, sans clé.

| Besoin | Source principale | Repli |
|---|---|---|
| Sol nu, zone proche | MNT LiDAR HD 50 cm | RGE ALTI 1 m (WMS-R `ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES`) |
| Sursol (MNH = MNS − MNT) | MNS LiDAR HD 50 cm | aucun : avertir |
| Texture | BD ORTHO / Ortho HR 20 cm (`ORTHOIMAGERY.ORTHOPHOTOS`) | Ortho-Express 20 cm |
| Horizon 1–50 km | RGE ALTI 5 m/25 m via WMS-R | Copernicus DEM GLO-30 (`s3://copernicus-dem-30m/`, sans compte) |
| Fond de carte UI | Plan IGN ou OSM | — |
| Photo 360° de contrôle (optionnel) | Panoramax API STAC | photo importée |

Règles :
- **Ne jamais coder en dur un nom de couche** : interroger `GetCapabilities` (WMS-R/WMTS), chercher par mots-clés (`LIDAR`, `MNT`, `MNS`, `ELEVATION`, `ORTHOPHOTOS`), consigner dans `data/sources.json`, justifier dans une ADR.
- Altimétrie : WMS GetMap en `image/x-bil;bits=32` (ou GeoTIFF float32), EPSG:2154, tuiles ≤ 2048 px, assemblage `rasterio.merge`. Si les dalles LiDAR HD 1 km × 1 km sont téléchargeables directement (GeoTIFF), stratégie alternative préférée pour la zone proche.
- Couverture LiDAR HD incomplète + zones nodata réglementaires : détecter les trous, basculer sur le repli, le signaler dans le rapport.
- Cache disque `data/cache/` indexé par hash (bbox + couche + résolution), retry avec backoff, User-Agent explicite, débit limité.
- Hors France (dernier) : Copernicus GLO-30 + Sentinel-2 avec avertissement.

## 3. Architecture
```
src/vueterrain/
  domain/       modèles purs (Bbox, Viewpoint, SceneObject, Raster, PanoramaBuffers…), protocoles
  acquisition/  clients Géoplateforme, Copernicus, Panoramax + cache
  terrain/      fusion MNT/MNS, maillage, texture UV
  horizon/      profil d'horizon lointain (courbure + réfraction)
  viewshed/     rendu panoramique, buffers profondeur/ID, métriques, heatmap
  objects/      catalogue paramétrique + import glTF/OBJ
  export/       glTF/GLB, OBJ+MTL, PLY, GeoTIFF, script Blender
  app/          Streamlit
tests/          pytest, synthétique + 1 zone réelle en fixture
```
Bibliothèques imposées : rasterio, pyproj, numpy, shapely, httpx, owslib, trimesh, pyvista, pillow, streamlit + streamlit-folium, pystac-client, numba (option), scipy. Blender = cible optionnelle, jamais dépendance. Toute autre bibliothèque → ADR.

Choix techniques :
- **Maillage** : grille régulière MNS (vue) et MNT (poser les objets), **décimation adaptative** (50 cm près des points de vue, plus grossier au loin). Coordonnées locales centrées ; origine L93 dans les métadonnées.
- **Texture** : ortho reprojetée exactement sur l'emprise, UV planaire XY → (u, v).
- **Exports** : `terrain.glb` (priorité 1), `terrain.obj` + `.mtl` + `.jpg`, `mns.tif`/`mnt.tif`/`ortho.tif`, `import_blender.py` (charge le GLB, caméra au point de vue, caméra panoramique équirectangulaire).
- **Horizon** : 3600 rayons (0,1°) sur DEM étendu ; élévation angulaire max avec courbure + réfraction (k ≈ 0,13) : `h_corr = h − d²·(1−k)/(2R)`. Sorties `horizon_<pv>.csv` (azimut, élévation, distance crête) et `.png`. Injecté dans le panorama comme fond.
- **Panoramax (optionnel)** : photo 360° la plus proche, superposer la ligne d'horizon calculée. Aucune photo = cas normal.

## 4. Impact visuel (cœur métier)
Pour chaque point de vue P :
1. **Panorama de référence** équirectangulaire 360°, ≥ 0,1°/px dans la bande −20°…+30°. Buffers couleur, profondeur (m), ID (sol proche / sursol / horizon lointain / ciel). Moteur : rendu hors écran pyvista ou lancer de rayons numpy/numba sur le MNS ; choix par ADR avec benchmark.
2. **Rendu avec objets** : mêmes buffers + ID par objet.
3. **Métriques par objet** : angle solide (sr), emprise angulaire (Δaz × Δél) ; **% de paysage masqué** (objet visible ET profondeur de référence > `seuil_paysage` = 150 m ou ciel/horizon) ; **% de ligne d'horizon masquée** dans les directions d'intérêt ; pondération secteur (1 dans le secteur, cosinus sur ±30°, 0 ailleurs) ; **score 0–100** documenté en ADR et paramétrable.
4. **Heatmap** pour un objet (ex. abri 3 × 2 × 2,3 m) : positions candidates pas 1 m, exclure pentes > 15 % et zones de sursol. **Pas de rendu par position** : projeter les 8 coins de la boîte englobante dans le panorama, tester contre la profondeur de référence (occlusion relief/végétation), score par lecture des buffers. Rendu complet seulement pour les 5 meilleures. Multi-PV : moyenne pondérée.
5. **Sorties** : vues humaines `vue_<pv>_avant/apres/diff.png` (ADR 0011, remplacent les panoramas 360° `panorama_avant/apres.png`), diff surligné, `heatmap_<objet>.tif` + overlay PNG sur ortho, `rapport.html`.

**Tests de référence obligatoires (TDD, synthétique)** :
- plan horizontal + boîte 2 m de haut à 10 m → emprise angulaire = valeur analytique (`atan`) à ±0,5° ;
- colline entre P et l'objet → objet invisible, impact 0 ;
- objet hors secteur d'intérêt → impact pondéré nul ou presque ;
- horizon d'une montagne conique à 20 km → élévation analytique avec correction de courbure.

## 5. Interface (Streamlit, page unique)
1. Carte (Plan IGN / ortho / OSM) + outil rectangle (Leaflet Draw), surface affichée ; refus au-delà de 500 m × 500 m (réglable) avec explication.
2. Bouton « Générer le terrain » + progression (altimétrie, ortho, horizon, maillage, exports).
3. Points de vue par clic : hauteur d'œil (assis 1,10 / debout 1,65 / perso), secteur d'intérêt.
4. Objets par clic : type, dimensions, rotation, couleur ; altitude auto sur MNT.
5. Résultats : panoramas avant/après, métriques, heatmap superposable, téléchargements (GLB, OBJ, GeoTIFF, script Blender, rapport).
6. Sessions en JSON. CLI équivalente `vueterrain generate --bbox … --viewpoint …`.

## 7. Acceptation
- Zone test : voir CLAUDE.md (bbox 200 m × 200 m près de 43.2235 N, 1.1562 E) + zone de secours RGE ALTI seul.
1. < 5 clics (hors objets) pour un GLB texturé.
2. Altimétrie exportée = source à ±5 cm sur 20 points aléatoires (test automatisé).
3. Panorama montre le relief lointain ; CSV d'horizon produit.
4. Abri → métriques + avant/après ; heatmap trouve mieux que la position initiale.
5. Aucun appel vers un service payant/à clé (test listant les hôtes contactés).
6. `uv run pytest` vert, ruff et mypy propres.
