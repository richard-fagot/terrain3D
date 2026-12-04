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

## 5. Hôtes réseau

Liste des hôtes auxquels le projet envoie des requêtes, établie à partir du code du dépôt
(`src/vueterrain`, `scripts/`) et des bibliothèques d'interface installées (folium, streamlit-folium).

### 5.1 Code Python

Seuls ces hôtes sont déclarés, dans `ALLOWED_HOSTS` (`vueterrain.acquisition.http`), qui est le
seul endroit où des hôtes sont déclarés. Toute autre requête est refusée. Les URL des services sont
lues dans `data/sources.json`.

| Hôte | Service | Licence ou conditions | Appelé par |
|---|---|---|---|
| `data.geopf.fr` | Géoplateforme IGN (WMS-R, WFS, WMTS, GetCapabilities) | Licence Ouverte Etalab 2.0, sans clé | `acquisition/geoplateforme.py`, `acquisition/` (replis, ortho), `scripts/scout_sources.py` |
| `copernicus-dem-30m.s3.amazonaws.com`, `copernicus-dem-30m.s3.eu-central-1.amazonaws.com` | Copernicus DEM GLO-30 sur AWS open data | Copernicus DEM, gratuit, avec attribution (section 1) | `acquisition/copernicus.py` |
| `api.panoramax.xyz`, `panoramax.ign.fr` | API Panoramax (recherche de photos 360°, optionnel) | CC-BY-SA 4.0 pour les photos | `acquisition/panoramax.py` |
| `panoramax.openstreetmap.fr` | Fichiers images des photos Panoramax (optionnel) | CC-BY-SA 4.0 pour les photos | `acquisition/panoramax.py` (fichiers renvoyés par l'API) |
| `tile.openstreetmap.org` | Tuiles OpenStreetMap | ODbL, politique d'usage des tuiles OSM | Dans la liste blanche, mais non appelé par le code Python : seulement par le navigateur (5.2) |

### 5.2 Navigateur (interface Streamlit)

Le navigateur de l'utilisateur charge les éléments suivants. Ces requêtes ne passent pas par le code
Python et ne sont pas couvertes par `ALLOWED_HOSTS` ; le choix est documenté dans l'ADR 0009.

| Hôte | Contenu | Licence |
|---|---|---|
| `data.geopf.fr` | Fonds de carte Plan IGN et Orthophoto IGN (tuiles WMTS) | Licence Ouverte Etalab 2.0 |
| `tile.openstreetmap.org` | Fond de carte OpenStreetMap | ODbL, © contributeurs OpenStreetMap |
| `cdn.jsdelivr.net` | Leaflet 1.9.4 (JS et CSS), Bootstrap 5.2.2, Font Awesome 6.2.0, feuille de style folium | MIT (bibliothèques open source) |
| `cdnjs.cloudflare.com` | Leaflet.awesome-markers 2.0.2, Leaflet.draw 1.0.2 | MIT |
| `code.jquery.com` | jQuery 3.7.1 | MIT |

Les CDN ne servent que des bibliothèques libres, sans clé ni quota facturable. Hors ligne, la carte
de l'interface ne s'affiche pas.

### 5.3 Télémétrie Streamlit

La télémétrie de Streamlit (`data.streamlit.io`) est **désactivée** : `.streamlit/config.toml`
contient `browser.gatherUsageStats = false`. Ce réglage n'est pris en compte que si l'application
est lancée depuis la racine du dépôt ; la commande recommandée `uv run vueterrain ui` passe ces
options explicitement, quel que soit le répertoire courant. Voir
l'ADR 0009.
