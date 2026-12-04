# VueTerrain

VueTerrain produit un terrain 3D texturé à partir des données ouvertes de l'IGN (MNT et MNS
LiDAR HD, orthophotographie) et mesure l'impact visuel d'un objet (abri, cabane, poteau,
portique…) depuis un ou plusieurs points de vue. Il calcule un panorama à 360° avec et sans
l'objet, les métriques d'emprise et de masquage, une carte de chaleur des emplacements les moins
gênants, et un rapport HTML.

Le projet est 100 % gratuit : aucune clé d'API, aucun compte, aucun service payant. Les seuls
hôtes contactés sont `data.geopf.fr` (Géoplateforme IGN), le bucket Copernicus DEM sur AWS,
l'API et les assets Panoramax, et les tuiles OpenStreetMap (liste blanche dans
`vueterrain.acquisition.http`).

<p align="center">
  <img src="docs/captures/blender_overview.png" alt="Vue d'ensemble du terrain texturé dans Blender" width="60%">
</p>

| | |
|---|---|
| ![Terrain texturé ouvert dans F3D](docs/captures/f3d_terrain.png) | ![Panorama équirectangulaire 360° rendu dans Blender](docs/captures/blender_panorama.png) |
| Terrain texturé (GLB) ouvert dans F3D | Panorama équirectangulaire 360° rendu dans Blender |

## Fonctionnalités

- **Acquisition automatique** dans une zone rectangulaire (Lambert-93, EPSG:2154) : MNT et MNS
  LiDAR HD à 0,5 m, orthophoto à 20 cm, relief lointain jusqu'à 100 km, avec cache disque.
- **Replis signalés** : RGE ALTI 1 m là où le LiDAR HD manque, Ortho-Express si moins de 90 % des
  pixels de la BD ORTHO sont utiles, Copernicus GLO-30 hors de France ou dans les trous du relief lointain. Chaque repli est
  consigné dans les métadonnées et le rapport.
- **Terrain 3D texturé** : maillage TIN adaptatif (≈ 50 cm près des points de vue, plus grossier
  au loin), texture UV planaire, altimétrie exacte aux nœuds proches (ADR 0008).
- **Exports** : GLB (format prioritaire), OBJ + MTL + JPEG, PLY optionnel, GeoTIFF des MNT, MNS
  et ortho, `metadata.json`, script `import_blender.py`.
- **Horizon lointain** : profil d'horizon sur 3600 azimuts, corrigé de la courbure terrestre et
  de la réfraction (k = 0,13), exporté en CSV et en PNG.
- **Panoramas** : référence, avec objets, différence surlignée, zoom sur le secteur d'intérêt.
- **Objets paramétriques** (boîte, cylindre) et maillages glTF/OBJ importés.
- **Métriques d'impact** par objet et point de vue : angle solide, emprise angulaire,
  pourcentage de paysage et de ligne d'horizon masqués, score 0–100 pondéré par secteur (ADR 0004).
- **Carte de chaleur** : positions candidates au pas de 1 m, exclusions (sursol, pente > 15 %),
  top 5 validé par rendu exact, meilleure position dans le secteur d'intérêt.
- **Contrôle Panoramax** optionnel : une photo 360° de la zone, avec la ligne d'horizon calculée
  superposée (verdict « non concluant » si la photo est trop éloignée ou sans relief).
- **Rapport HTML** autonome (images intégrées) avec les métriques, les sources, les limites et les
  attributions.

## Captures

Les captures ci-dessus viennent de la zone test (200 m × 200 m, Haute-Garonne) ; le panorama
est un rendu Blender de test.

## Installation

Trois commandes, depuis un terminal :

```bash
git clone https://github.com/richard-fagot/terrain3D.git && cd terrain3D
uv sync
uv run streamlit run src/vueterrain/app/main.py
```

`uv sync` installe les dépendances dans `.venv/`. Pour accélérer les calculs avec numba
(extra optionnel) : `uv sync --extra fast`.

## Prérequis

- **Python ≥ 3.11** (géré par `uv`, qui peut installer la version nécessaire).
- **[uv](https://docs.astral.sh/uv/)** pour installer les dépendances et lancer les commandes.
- Une connexion Internet au premier lancement (téléchargement des données IGN, Copernicus,
  Panoramax). Ensuite, le cache permet de rejouer une analyse sans réseau (voir la FAQ du guide).
- **Blender** (optionnel) pour ouvrir la scène avec `import_blender.py` et produire des rendus.
  Ce n'est jamais une dépendance du projet.
- **F3D** (optionnel) pour visualiser le GLB. Idem, hors dépendances.

## Interface web

<!-- TODO phase 5 -->
La section sera complétée en phase 5 : tracé de la zone sur la carte, génération du terrain,
points de vue, secteurs, objets et résultats. Voir `docs/GUIDE.md`.

## Ligne de commande

<!-- TODO phase 5 -->
La section sera complétée en phase 5 avec les sous-commandes de `uv run vueterrain --help`.

## Sorties produites

Le dossier d'export (`export_all`) contient :

| Fichier | Contenu |
|---|---|
| `terrain.glb` | Terrain texturé au format glTF (Y haut). Les métadonnées VueTerrain (origine L93, attributions) sont dans `scenes[0].extras`. |
| `scene_objets.glb` | Terrain et objets dans un même GLB (seulement si des objets sont fournis). |
| `terrain.obj`, `terrain.mtl`, `terrain.jpg` | Même maillage en OBJ (Z haut), matériau et texture JPEG q = 90. |
| `terrain.ply` | Maillage PLY ASCII (seulement avec `with_ply=True`). |
| `mnt.tif` | MNT sol nu, GeoTIFF float32 EPSG:2154, altitudes NGF-IGN69. |
| `mns.tif` | MNS (surface, sursol inclus), même format. |
| `ortho.tif` | Orthophoto RGB, avec canal alpha si des pixels sont vides. |
| `metadata.json` | Repère (origine L93), attributions, licences, provenance des couches, statistiques du maillage, points de vue, objets, fichiers produits. |
| `import_blender.py` | Script autonome d'import dans Blender (`blender --python import_blender.py -- <dossier>`). |

Le dossier d'analyse (`run_analysis`) contient :

| Fichier | Contenu |
|---|---|
| `horizon_<pv>.csv` | Horizon par azimut : azimut, élévation (°), distance de crête (m). L'en-tête donne la cascade de MNT, la convergence γ et les attributions. |
| `horizon_<pv>.png` | Profil d'horizon, attributions en pied d'image. |
| `panorama_avant.png` | Panorama de référence, sans objet. |
| `panorama_apres.png` | Panorama avec les objets. |
| `panorama_diff.png` | Différence entre les deux, objets surlignés. |
| `panorama_secteur.png` | Zoom ×3 sur le secteur d'intérêt (`panorama_secteur1.png` pour le second secteur). |
| `panorama_buffers.npz` | Buffers profondeur et ID avant/après, azimuts et élévations. |
| `heatmap_<objet>.tif` | Score d'impact par position, GeoTIFF EPSG:2154 (NaN = position exclue). |
| `heatmap_<objet>.png` | Carte de chaleur superposée à l'ortho, top 5 et meilleure position dans le secteur. |
| `panoramax_controle.jpg` | Photo 360° Panoramax avec la ligne d'horizon calculée (seulement si une photo est fournie). |
| `rapport.html` | Rapport autonome : points de vue, métriques, panoramas, heatmap, contrôle Panoramax, limites, sources et attributions. |

Avec plusieurs points de vue, les panoramas, les buffers et le contrôle Panoramax portent le
suffixe `_<pv>`. Le script `import_blender.py --render` écrit en plus `renders/` (vue d'ensemble,
vue perspective et panorama par point de vue).

## Utilisation en Python

L'enchaînement `acquire` → `export_all` → `run_analysis` est celui du test réseau
`tests/test_analysis_network.py`. Les signatures ci-dessous sont celles du code.

```python
from vueterrain.acquisition import acquire
from vueterrain.analysis import make_sector, run_analysis
from vueterrain.domain import Bbox, ObjectShape, SceneObject, Viewpoint
from vueterrain.export import export_all

bbox = Bbox(550_000, 6_237_700, 550_200, 6_237_900)  # Lambert-93, 200 m × 200 m
pv_xy = (550_100.0, 6_237_800.0)

# 1. Acquisition : MNT, MNS, ortho, relief lointain (cache disque)
acq = acquire(bbox, [pv_xy])
scene = acq.scene

# 2. Point de vue (œil à 1,10 m, secteur 150°–240°) et objet
vp = Viewpoint("terrasse", *pv_xy, eye_height=1.10, sectors=(make_sector(150, 240),))
abri = SceneObject(
    "abri", ObjectShape.BOX, 550_120.0, 6_237_770.0,
    height=2.3, width=3.0, depth=2.0, rotation_deg=195.0, name="Abri",
)  # fmt: skip

# 3. Export : terrain.glb, terrain.obj, GeoTIFF, metadata.json, import_blender.py
export_all(scene, "out/zone_test", viewpoints=[vp], objects=[abri])

# 4. Analyse : horizon, panoramas, métriques, heatmap, rapport.html
res = run_analysis(scene, [vp], [abri], "out/zone_test_analyse", heatmap_for="abri")
print(res.metrics_for("abri")[0].score, res.heatmap_initial_score)
```

Signatures utiles :

- `acquire(bbox, viewpoints_xy=(), far_radius_m=100_000.0, progress=None, *, resolution, far_resolution, with_ortho, with_panoramax, mid_radius_m, …) -> AcquisitionResult` ; `acq.scene` est une `TerrainScene`, `acq.warnings` liste les replis et trous.
- `export_all(scene, out_dir, viewpoints=(), objects=(), progress=None, *, near_radius=60.0, max_error=0.5, decimate=True, with_ply=False) -> dict[str, Path]`.
- `run_analysis(scene, viewpoints, objects, out_dir, params=ImpactParams(), heatmap_for=None, panoramax=None, progress=None, *, far_dems=None, …) -> AnalysisResult`. `heatmap_for` accepte l'identifiant d'un objet de `objects`.
- `make_sector(az_start, az_end, params=None, label="")` : secteur d'intérêt en nord Lambert-93.

Les azimuts de l'API sont en nord du quadrillage Lambert-93, comme dans les fichiers produits
(voir « Données et précision »).

## Données et précision

### Sources

| Besoin | Source principale | Résolution | Repli |
|---|---|---|---|
| MNT sol nu, zone proche | IGN LiDAR HD, MNT (WMS-R Géoplateforme) | 0,5 m | RGE ALTI, sur les trous uniquement |
| MNS sursol, zone proche | IGN LiDAR HD, MNS | 0,5 m | aucun : sursol inconnu (signalé) |
| Orthophoto | BD ORTHO (`ORTHOIMAGERY.ORTHOPHOTOS`) | 20 cm | Ortho-Express 2025 |
| Anneau intermédiaire (≈ 2 km) | MNS LiDAR HD réduit à 5 m par maximum de blocs 5 × 5 | 5 m | RGE ALTI 5 m (sol nu) |
| Relief lointain (100 km) | RGE ALTI, demandé à 25 m jusqu'à 50 km puis à 50 m (sources natives de 1, 5 ou 25 m selon la zone) | 25–50 m | Copernicus GLO-30 (MNS), hors France et trous |
| Fond de carte (interface) | Plan IGN (WMTS) | — | OpenStreetMap |
| Photo 360° de contrôle | Panoramax (optionnel) | — | aucune photo : cas normal |

Les noms de couches ne sont jamais codés en dur : ils sont lus dans `data/sources.json`, produit
par `scripts/scout_sources.py` (découverte rejouable par GetCapabilities). Les décisions sont
consignées dans `docs/adr/0002-sources-donnees.md`.

### Nord : quadrillage Lambert-93 et nord vrai

Tous les azimuts internes (panoramas, horizons, CSV, secteurs, rotations d'objets) sont comptés
depuis le **nord du quadrillage Lambert-93**, c'est-à-dire l'axe +Y d'EPSG:2154. Le nord
géographique diffère de la **convergence des méridiens** γ :

- azimut vrai = azimut Lambert-93 + γ ;
- γ ≈ −1,34° au point test, environ −5,4° à la pointe bretonne, environ +3,4° en Alsace ;
- γ est indiqué dans le CSV d'horizon, les images et le rapport.

Les fonctions `grid_to_true_azimuth` et `true_to_grid_azimuth` (module `vueterrain.viewshed`,
exportées par `vueterrain.analysis`) convertissent dans les deux sens. Voir ADR 0001.

### Précision mesurée sur la zone test

- Altimétrie exportée égale aux dalles sources aux nœuds (GeoTIFF : écart nul sur 2 000 points).
- Maillage : erreur verticale maximale de 0,498 m loin des points de vue, nulle dans un rayon de
  60 m, RMS de 4,5 cm (ADR 0008).
- LiDAR HD contre RGE ALTI sur 20 points : biais +0,27 m, RMSE 0,41 m (ADR 0002). Sur une autre
  bande de test, le raccord LiDAR HD / RGE ALTI limite le saut résiduel à 0,18 m (ADR 0005).
- Horizon contrôlé indépendamment à ±0,07° sur quatre sommets pyrénéens (journal du plan).
- Panorama : 0,1° par pixel, de −20° à +30° en élévation (3600 × 500 pixels).

### Temps de calcul indicatifs

Mesurés sur le conteneur de développement (ADR 0003 et ADR 0008) : analyse complète de la zone
test en 9 à 11 s hors téléchargements ; maillage d'une zone de 500 m × 500 m en environ 46 s
(26 s avec `near_radius = 40` m et `max_error = 1,0`).

## Limites connues

- **Rendu 2,5D** : le terrain est un champ de hauteur. Les surplombs (dessous d'arbres, auvents,
  ponts, porches) ne sont pas modélisés.
- **Œil sur le MNT, maillage sur le MNS** : sous un arbre ou un toit, la caméra peut se trouver
  dans la surface affichée. `metadata.json` donne `dsm_minus_dtm_m` par point de vue, et
  `import_blender.py` avertit.
- **Relief lointain en sol nu** : les anneaux en MNT (RGE ALTI) n'ont ni végétation ni bâti. La
  ligne d'horizon est alors sous-estimée et l'impact réel peut être plus faible. Le rapport le signale.
- **Copernicus GLO-30** (repli lointain) est un MNS à 30 m, altitudes EGM2008 (écart inférieur
  à 1 m environ à NGF-IGN69). Sa résolution est grossière.
- **Pas d'anticrénelage** : les arêtes d'objets sont exactes au centre de pixel près.
- **Objets** : en panorama et en heatmap, un maillage importé et un cylindre sont traités par
  leur boîte englobante (ADR 0003 et ADR 0004).
- **Score** : c'est un indicateur construit (pondérations et saturations paramétrables, ADR 0004),
  à comparer entre positions, pas une mesure physique.
- **Panoramax** : les photos sont prises au sol et peu nombreuses. Sur la zone test, aucune photo
  n'est à moins de 2 km, et la première est à environ 5,25 km (ADR 0002). Le contrôle ne détecte
  pas automatiquement la ligne de ciel de la photo : le verdict « non concluant » est fréquent.
- **Hors de France** : le projet vise la France métropolitaine. Hors couverture LiDAR HD et
  RGE ALTI, seul le relief lointain bascule sur Copernicus. Sentinel-2, prévu par la spécification,
  n'est pas implémenté.
- **Littoral** : en topo-bathymétrie (RGE ALTI à 25 m, golfe du Morbihan), des creux côtiers de
  quelques mètres sous 0 peuvent apparaître dans le relief lointain (ADR 0002).
- **Surface** : la limite de l'interface est de 500 m × 500 m par défaut (réglable). Au-delà de
  400 m de côté, `max_error = 1,0` est recommandé pour garder le temps de maillage raisonnable.

## Développement

### Commandes

```bash
uv run pytest                       # tests (les tests réseau sont exclus)
uv run pytest -m network            # tests réseau réels : data.geopf.fr, Copernicus, Panoramax
uv run pytest -m network tests/test_analysis_network.py -s   # analyse complète de la zone test
uv run ruff check . && uv run ruff format --check .
uv run mypy                         # configuration dans pyproject.toml
uv run vueterrain --help            # CLI
```

Les tests réseau écrivent dans `out/` (ignoré par git). Si `uv` affiche un avertissement sur
`UV_NATIVE_TLS`, faire `unset UV_NATIVE_TLS` : il est sans conséquence.

### Structure

```
src/vueterrain/
  domain/       modèles purs (Bbox, Viewpoint, SceneObject, Raster, PanoramaBuffers…), sans I/O
  acquisition/  clients Géoplateforme, Copernicus, Panoramax, cache disque, client HTTP
  terrain/      fusion MNT/MNS, maillage adaptatif, texture UV, requêtes d'altitude
  horizon/      horizon lointain (courbure et réfraction), CSV et PNG
  viewshed/     rendu panoramique, métriques, score, heatmap, nord L93
  objects/      catalogue paramétrique et import glTF/OBJ, pose sur le MNT
  export/       GLB, OBJ + MTL + JPEG, PLY, GeoTIFF, metadata.json, script Blender
  analysis/     orchestration run_analysis, images, GeoTIFF, Panoramax, rapport HTML
  app/          interface Streamlit
  cli.py        ligne de commande
  pipeline.py   assemblage de haut niveau de l'interface et de la CLI
tests/          pytest : synthétique d'abord, zone réelle en test réseau
scripts/        découverte des sources, captures F3D, vérification des visionneuses
docs/           SPEC.md, PLAN.md, GUIDE.md, ATTRIBUTIONS.md, adr/, captures/
data/           sources.json (découverte), samples/ (échantillons), cache/ (ignoré)
```

Les scripts du dossier `scripts/` :

- `scout_sources.py` : découverte des couches (GetCapabilities, WFS) et mise à jour de `data/sources.json`.
- `f3d_capture.py` : capture PNG d'un GLB avec F3D (bibliothèque `f3d`).
- `check_glb_viewers.sh` : vérifie l'ouverture du GLB dans F3D et dans Blender (`bpy`), sous Xvfb.
- `bpy_run_import.py` : lance `import_blender.py` via `runpy`, à exécuter avec Blender.
- `shrink_captures.py` : réduit les captures PNG pour le dépôt.

### Décisions d'architecture (ADR)

- [0001](docs/adr/0001-conventions-geometriques.md) : conventions géométriques et interfaces du domaine.
- [0002](docs/adr/0002-sources-donnees.md) : sources de données, nodata, grille native, replis.
- [0003](docs/adr/0003-moteur-rendu-panoramique.md) : moteur de rendu panoramique et d'horizon (lancer de rayons numpy).
- [0004](docs/adr/0004-score-impact.md) : métriques et score d'impact visuel.
- [0005](docs/adr/0005-acquisition-grille-et-replis.md) : module d'acquisition, grille de sortie, replis, client HTTP.
- [0006](docs/adr/0006-portee-relief-lointain.md) : portée et résolution du relief lointain.
- [0007](docs/adr/0007-maillage-adaptatif-et-exports.md) : maillage adaptatif et exports.
- [0008](docs/adr/0008-controle-maillage-et-acceptation.md) : contrôle exact du maillage et critère de précision.

### Agents

Le projet a été construit avec des sous-agents décrits dans `.claude/agents/` : `geodata-scout`
(sources), `acquisition-dev`, `terrain-dev`, `viewshed-architect` (rendu et métriques), `ui-dev`,
`test-runner`, `reviewer` et `docs-writer`. Le suivi d'avancement est dans `docs/PLAN.md`.

## Licences et attributions

- **Code** : licence MIT, déclarée dans `pyproject.toml`. Le dépôt ne contient pas encore de
  fichier `LICENSE` à la racine.
- **Données** : elles restent sous les licences de leurs producteurs. Les attributions
  obligatoires, affichées dans l'interface et écrites dans les métadonnées d'export, sont :
  - © IGN – Licence Ouverte Etalab 2.0 (LiDAR HD, RGE ALTI, BD ORTHO, Plan IGN) ;
  - © contributeurs OpenStreetMap (fond de carte, ODbL) ;
  - Panoramax – CC-BY-SA 4.0 (photos 360° ; les images dérivées restent sous CC-BY-SA 4.0) ;
  - Copernicus DEM © DLR/Airbus, texte complet dans `docs/ATTRIBUTIONS.md`.
- Sources, licences exactes, liens et lieux d'affichage : [`docs/ATTRIBUTIONS.md`](docs/ATTRIBUTIONS.md).

## Documentation

- [`docs/GUIDE.md`](docs/GUIDE.md) : parcours utilisateur pas à pas, lecture du rapport, ouverture
  du GLB, FAQ.
- [`docs/SPEC.md`](docs/SPEC.md) : spécification fonctionnelle et technique.
- [`docs/PLAN.md`](docs/PLAN.md) : plan de phases et journal.
- [`docs/adr/`](docs/adr/) : décisions d'architecture.
