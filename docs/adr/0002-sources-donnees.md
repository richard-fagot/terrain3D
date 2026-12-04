# ADR 0002 — Sources de données

Statut : accepté. Découverte du 2026-12-04, rejouable : `uv run python scripts/scout_sources.py`.
Les chiffres ci-dessous viennent de `data/sources.json` (section `findings`), produit par le script,
sauf mention « constat manuel ».

## Contexte
Il faut de l'altimétrie flottante haute précision, une ortho 20 cm, un relief lointain et un repli,
100 % gratuit et sans clé. Les noms de couches ne sont jamais codés en dur : ils sont lus dans
`data/sources.json` (recherche par mots-clés + critère de choix, consignés par besoin). Le typename
de l'index LiDAR HD et celui de la « qualité RGE ALTI » sont eux aussi découverts dans le
GetCapabilities WFS.

## Options examinées
- **Dalles LiDAR HD « téléchargement direct »** : pas de fichiers statiques. L'index WFS
  (`IGNF_LIDAR-HD_METADONNEE:metadata`) donne les dalles 1 km ; `url_mnt`/`url_mns` sont de simples
  GetMap WMS-R GeoTIFF 2000×2000 (0,5 m). Même service que le WMS-R : on garde le WMS-R pour toute
  emprise et l'index sert à détecter la couverture (0 entité = pas de LiDAR HD).
- **Couche `IGNF_LIDAR-HD_MNT_ELEVATION.MIXED.WGS84G`** : écartée. Sur la zone de secours (sans
  LiDAR HD) elle renvoie des altitudes valides (14–22 m) : elle comble les trous avec une autre
  source, donc masque l'absence de LiDAR.
- **WMTS** pour l'ortho : `PM_0_19`, ≈ 0,30 m/px au zoom max (mesuré dans le GetCapabilities) ; le
  WMS-R donne 0,2 m. WMTS gardé pour le fond de carte uniquement.
- **MNT/MNS** : `image/x-bil;bits=32` (octets bruts, sans en-tête) ou `image/geotiff` float32 ;
  identiques valeur pour valeur (vérifié).

## Décision
| Besoin | Source |
|---|---|
| `dtm_near` | WMS-R `IGNF_LIDAR-HD_MNT_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93`, BIL, 0,5 m |
| `dsm_near` | WMS-R `IGNF_LIDAR-HD_MNS_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93`, idem |
| `dtm_fallback`, `far_dem` | WMS-R `ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES` (RGE ALTI : 1 m, 5 m ou 25 m selon la zone) |
| `ortho` | WMS-R `ORTHOIMAGERY.ORTHOPHOTOS`, JPEG, 20 cm |
| `ortho_fallback` | WMS-R Express, millésime le plus récent **couvrant la bbox** (contrôle non-vide) |
| `far_dem_fallback` | Copernicus GLO-30, COG S3 public, lecture partielle GDAL `/vsicurl/` |
| `panoramax` | STAC `https://api.panoramax.xyz/api/search?bbox=` (optionnel) |
| `basemap` | WMTS `GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2` (PM, png) ; repli OSM |

Le millésime Express le plus récent (`RVB-EXPRESS.2026`) est trouvé par le motif mais **rejeté** :
0 % de pixels non vides sur la bbox test ; `ORTHO-EXPRESS.2025` (100 %) est retenu.

Zone de secours (sans LiDAR HD, avec RGE ALTI) : L93 `704200, 7059200, 704400, 7059400` (Lille) ;
vérifiée à chaque exécution (index WFS vide dans bbox + 500 m, LiDAR 100 % nodata, RGE ALTI valide).

## Règles de lecture (obligatoires pour acquisition)
### Nodata — le WMS interpole à travers le nodata
- Valeurs : LiDAR HD `-9999`, RGE ALTI `-99999` (BIL et GeoTIFF). En mer RGE ALTI renvoie **`0.0` ou
  `-99999`** : les deux existent (observé près de Marseille). Ne pas traiter 0 comme nodata.
- Sur une requête **non native** (pixel plus grossier que la source), le serveur interpole
  entre nodata et valeurs réelles : sur un bord de couverture LiDAR à 100 m/px, 1758 pixels valent
  entre -9999 et -1000 (ex. -9997,46), 453 entre -1000 et -10, et 6138 pixels « mixtes » restent
  entre -10 et 0 ; RGE ALTI à 25 m : 840 / 36 / 11596 (jusqu'à -97947 et des valeurs « valides »
  vers -95 m).
- Sur la **grille native alignée du LiDAR HD** (0,5 m) : 0 valeur intermédiaire (mesuré sur des
  bords de couverture réels). Cette affirmation ne vaut **que pour le LiDAR HD** demandé à sa
  résolution native. Pour **RGE ALTI**, la contamination existe déjà dans la source : là où la
  mosaïque est issue d'une source à 5 m (ex. golfe du Morbihan), les pixels mixtes forment des blocs
  de 3 à 5 px, y compris à la résolution native de la requête. Un LiDAR HD demandé à une
  résolution non native (horizon, 1 m, …) est lui aussi interpolé par le serveur.
- Règle de masquage, **différenciée** (implémentée dans `acquisition/nodata.py`, valeurs lues dans
  `nodata_rule` de `sources.json`) :
  - **LiDAR HD sur sa grille native** : `nan = (a == nodata)` (égalité exacte, `-9999`), plus les
    non-finis. **Aucun seuil de type -10 m** : des fonds de carrière réels peuvent être sous -10 m
    (le garde-fou `mask_below = -1000` ne concerne aucune altitude réelle). Pas de dilatation.
  - **RGE ALTI et toute requête grossière/non native** : `nan = (a < mask_below) | (a < valid_min_m)`
    puis dilatation carrée de `ceil(résolution source / résolution demandée)` pixels (au moins
    `dilate_px`). La résolution source est lue localement via le WFS qualité
    (`ELEVATIONGRIDCOVERAGE.HIGHRES.QUALITY:source_fra`, valeur la plus grossière de l'emprise) ;
    si le WFS est indisponible, repli prudent de **5 px**. `coarse_valid_min_m = 0` n'est pas
    appliqué globalement (mer à 0 m légitime, polders sous 0) : les pixels mixtes entre -10 et 0
    sont couverts par la dilatation autour du nodata.
  - La dilatation se fait sur l'emprise assemblée (pas par tuile) : aucune couture.
- Valeurs de mer RGE ALTI : `0.0` conservé (altitude valide), `-99999` masqué.
- **Valeurs négatives résiduelles en zone topo-bathy** (golfe du Morbihan, RGE ALTI à 25 m) : la
  mosaïque contient des altitudes négatives légitimes (bathymétrie côtière) et des pixels mixtes
  entre -10 m et 0 que ni le seuil `valid_min_m` ni la dilatation ne distinguent de façon sûre.
  Elles sont conservées telles quelles quand elles sont ≥ `valid_min_m` ; le relief lointain peut
  donc contenir des creux côtiers fictifs de quelques mètres sous 0. Le moteur d'horizon ne doit
  pas les interpréter comme du relief (le ciel/la mer au niveau 0 prime) ; à re-mesurer si le
  rendu lointain y est sensible.

### Grille native alignée
Les dalles IGN ont leurs centres de pixel sur les multiples de la résolution (BBOX décalée de
-res/2 en X, +res/2 en Y). Formule : `minx = round(x/res)*res − res/2`, `maxy = round(y/res)*res + res/2`,
`maxx = minx + w·res`, `miny = maxy − h·res` (`aligned_grid()` du script).
Vérifié contre une dalle officielle `url_mnt` : écart max 0 m (aligné) contre 1,35 m (bbox
nominale) pour le MNT ; le MNS est indifférent (0 dans les deux cas). Pour RGE ALTI l'alignement
n'est pas démontrable (énergie haute fréquence identique aux 4 décalages) : même formule appliquée.

### Géoréférencement
Le BIL n'a pas de géoréférencement : `transform = from_bounds(*bbox, w, h)`. Les GeoTIFF serveur ont
un WKT `GEOGCS["unknown"…]` (`to_epsg() = None`) : forcer `crs_override = "EPSG:2154"`.
Endianness BIL : little-endian.

### Résolution effective de RGE ALTI
Lisible localement via le WFS `ELEVATIONGRIDCOVERAGE.HIGHRES.QUALITY:source_fra` (champs
`resolution`, `origine`, `precision`) : 1 m sur les zones test et de secours, 25 m / 5 m / 1 m dans
l'emprise de 50 km. Le WMS ne l'indique pas.

### Limites
5010 px par côté (annoncé dans le GetCapabilities ; 5010 accepté, 5011 refusé : mesuré). Viser
≤ 2048 px. 4096² en BIL ≈ 64 Mo, ~24 s (constat manuel du 2026-12-04).

### Copernicus GLO-30
Nom de dalle : `floor(lat)` et `floor(lon)` signés, puis valeur absolue (lon −1,5 → `W002`, vérifié
par HEAD 200). Pas de dalle en mer. Registration `AREA_OR_POINT=Point` (valeur au nœud : demi-pixel).
DSM (surface), altitudes EGM2008 (écart à NGF-IGN69 ≲ 1 m, constat manuel). Licence :
https://spacedata.copernicus.eu/en/web/guest/collections/copernicus-digital-elevation-model/#Licencing

## Panoramax : hôte d'asset hors liste blanche (option non retenue)
Certaines photos ont un asset redirigé vers un hébergeur (OVH) absent de la liste blanche. Option
**non retenue pour l'instant** : ajouter cet hôte. Le client ignore le candidat (consigné dans
`warnings`) et essaie le suivant ; réexaminer si trop de photos 360° sont écartées.

## Raccord LiDAR HD / RGE ALTI
Le repli RGE ALTI a un biais par rapport au LiDAR HD (mesuré jusqu'à ≈ 1 m, parfois plus). Le
module mesure le biais médian sur une bande de recouvrement de 20 m, le corrige et fond le résidu
local sur 10 m ; biais, écart-type et largeur de fondu sont dans `Provenance.notes` (ADR 0005).

## Conséquences
- Les couches LiDAR ne retombent pas sur RGE ALTI hors couverture : le client détecte le trou
  (index WFS, ou 100 % nodata après `nodata_rule`) et bascule lui-même.
- LiDAR vs RGE ALTI (zone test, 20 points) : biais +0,27 m, RMSE 0,41 m.
- Ortho : alias `HR.ORTHOIMAGERY.ORTHOPHOTOS` identique (hash) ; PNG ≈ 14,5× plus lourd que JPEG.
- Panoramax : aucune photo à < 2 km du point test ; première 360° à ≈ 5,25 km (CC-BY-SA-4.0, assets
  sur `panoramax.openstreetmap.fr`, `sd` = 2048×1024 téléchargé en échantillon).
- Échantillons dans `data/samples/` (manifest.json : bbox, couche, taille) ; seul
  `far_rgealti_50km_2000px.tif` (10 Mo) est ignoré par git.
