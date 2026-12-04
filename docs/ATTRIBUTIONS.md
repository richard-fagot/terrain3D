# Attributions, sources et licences

Ce document liste les données et les bibliothèques utilisées par VueTerrain, leur licence exacte,
le texte d'attribution à reproduire et les endroits où le projet l'affiche. Les licences des
données sont celles lues dans `data/sources.json` (découverte GetCapabilities) et dans les
constantes du code (`vueterrain.analysis.attributions`).

## 1. Données

| Source | Couches utilisées | Licence | Lien vers la licence | Texte d'attribution à reproduire |
|---|---|---|---|---|
| IGN, LiDAR HD : MNT et MNS | `IGNF_LIDAR-HD_MNT_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93`, `IGNF_LIDAR-HD_MNS_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93` | Licence Ouverte Etalab 2.0 | <https://www.etalab.gouv.fr/licence-ouverte-open-licence/> | © IGN – Licence Ouverte Etalab 2.0 |
| IGN, RGE ALTI (repli et relief lointain) | `ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES` | Licence Ouverte Etalab 2.0 | <https://www.etalab.gouv.fr/licence-ouverte-open-licence/> | © IGN – Licence Ouverte Etalab 2.0 |
| IGN, BD ORTHO / Ortho HR 20 cm | `ORTHOIMAGERY.ORTHOPHOTOS` | Licence Ouverte Etalab 2.0 | <https://www.etalab.gouv.fr/licence-ouverte-open-licence/> | © IGN – Licence Ouverte Etalab 2.0 |
| IGN, Ortho-Express (repli de l'ortho) | `ORTHOIMAGERY.ORTHOPHOTOS.ORTHO-EXPRESS.2025` | Licence Ouverte Etalab 2.0 | <https://www.etalab.gouv.fr/licence-ouverte-open-licence/> | © IGN – Licence Ouverte Etalab 2.0 |
| IGN, Plan IGN (fond de carte de l'interface) | `GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2` (WMTS) | Licence Ouverte Etalab 2.0 | <https://www.etalab.gouv.fr/licence-ouverte-open-licence/> | © IGN – Licence Ouverte Etalab 2.0 |
| OpenStreetMap (fond de carte de repli) | `tile.openstreetmap.org` | Open Database License (ODbL) | <https://www.openstreetmap.org/copyright> ; texte de la licence : <https://opendatacommons.org/licenses/odbl/> | © contributeurs OpenStreetMap |
| Panoramax (photos 360°, optionnel) | API STAC `api.panoramax.xyz` (et `panoramax.ign.fr`), assets sur `panoramax.openstreetmap.fr` | CC-BY-SA 4.0 (licence de chaque photo lue dans ses métadonnées) | <https://creativecommons.org/licenses/by-sa/4.0/> | Panoramax – CC-BY-SA 4.0, avec l'auteur de la photo quand il est connu |
| Copernicus DEM GLO-30 (relief lointain hors France et repli) | `copernicus-dem-30m` sur AWS (`s3`) | Copernicus DEM, gratuite, avec attribution | <https://spacedata.copernicus.eu/en/web/guest/collections/copernicus-digital-elevation-model/#Licencing> ; document utilisé par le code : <https://spacedata.copernicus.eu/documents/20126/0/CSCDA_ESA_Mission-specific+Annex.pdf> | Copernicus DEM © DLR e.V. 2010-2014 et © Airbus Defence and Space GmbH 2014-2018, fourni sous licence de l'UE (texte complet de `data/sources.json`) |

### Notes sur les textes d'attribution

- **Copernicus** : le texte complet de `data/sources.json` est à reproduire dans les documents
  diffusés. Le code affiche la forme abrégée « Copernicus DEM © DLR/Airbus » (interface, rapport,
  images) : elle est conservée pour l'affichage court, mais le texte complet est préférable dans les
  documents publiés.
- **Panoramax** : chaque photo porte son auteur et sa licence dans ses métadonnées. Quand le projet
  produit une image dérivée (contrôle d'horizon superposé), cette image reste sous CC-BY-SA 4.0 et
  l'auteur est indiqué.
- **OpenStreetMap** : la mention est obligatoire dès que la carte OSM est affichée.

## 2. Endroits où le projet affiche les attributions

| Sortie | Ce qui est écrit | Où dans le code |
|---|---|---|
| Interface web | Mentions sous la carte et sous les résultats : IGN, OSM, Panoramax, Copernicus | `app/mapview.py` (`FOOTER_ATTRIBUTIONS`), `app/main.py` |
| `terrain.glb` et `scene_objets.glb` | `scenes[0].extras.vueterrain` : `attributions`, `licenses`, origine L93, `generated_utc` | `export/metadata.py` (`gltf_extras`), `export/meshfiles.py` (`write_glb`) |
| `terrain.obj` | En-tête en commentaires : texte VueTerrain et attributions | `export/pipeline.py` (`export_all`) |
| `terrain.jpg` | Commentaire JPEG (COM), EXIF `ImageDescription` et `Copyright` | `terrain/texture.py` |
| `terrain.ply` (si `with_ply`) | Lignes `comment` en ASCII après l'en-tête | `export/meshfiles.py` (`write_ply`) |
| `mnt.tif`, `mns.tif`, `ortho.tif` | Balises GeoTIFF `ATTRIBUTION`, `LICENSE`, `SOURCE`, `LAYER` | `export/geotiff.py` (`provenance_tags`) |
| `heatmap_<objet>.tif` | Balise `VUETERRAIN_ATTRIBUTION` | `analysis/run.py` |
| `horizon_<pv>.csv` | Lignes `# source:` et `# attribution:` en tête de fichier | `horizon/io.py` (`write_horizon_csv`) |
| `horizon_<pv>.png` | Attributions en pied d'image et métadonnée PNG `Copyright` | `horizon/io.py` (`horizon_to_png`) |
| `panorama_*.png`, `heatmap_<objet>.png` | Attributions en pied d'image et métadonnée PNG `Copyright` | `analysis/images.py` (`save_png`, pieds d'image) |
| `panoramax_controle*.jpg` | Légende : photo, auteur, licence CC-BY-SA 4.0, date | `analysis/panoramax.py` |
| `metadata.json` | `attributions`, `licenses`, `provenance` (source, couche, licence, notes) pour chaque couche | `export/metadata.py` (`build_metadata`) |
| `rapport.html` | Tableau « Sources, précision et replis » avec licence par couche, section « Attributions et licences » avec liens, paragraphe sur les données IGN, OSM, Panoramax et Copernicus | `analysis/report.py` |

## 3. Bibliothèques

Licences lues dans les métadonnées des paquets installés par `uv sync`.

| Bibliothèque | Licence |
|---|---|
| numpy | BSD-3-Clause (et composants tiers permissifs) |
| rasterio (GDAL embarqué dans les roues) | BSD-3-Clause (GDAL : licence de type MIT/X) |
| pyproj | MIT |
| shapely | BSD-3-Clause |
| httpx | BSD-3-Clause |
| owslib | BSD-3-Clause |
| trimesh | MIT |
| pyvista | MIT |
| pillow | MIT-CMU (HPND) |
| streamlit | Apache-2.0 |
| streamlit-folium | MIT (paquet installé sans fichier de licence : à confirmer sur le dépôt amont) |
| folium | MIT |
| pystac-client | Apache-2.0 |
| scipy | BSD-3-Clause |
| numba (extra `fast`) | BSD-2-Clause (non installé dans l'environnement de vérification : à confirmer) |
| pytest, ruff, mypy (développement) | MIT |

## 4. Licence du projet

Le code est déclaré sous licence MIT dans `pyproject.toml`. Le dépôt ne contient pas encore de
fichier `LICENSE` : à ajouter avant diffusion.
