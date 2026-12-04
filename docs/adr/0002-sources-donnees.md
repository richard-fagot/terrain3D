# ADR 0002 — Sources de données

Statut : accepté (découverte du 2026-12-04, rejouable : `uv run python scripts/scout_sources.py`).

## Contexte
Il faut de l'altimétrie flottante haute précision, une ortho 20 cm, un relief lointain et un repli,
100 % gratuit et sans clé. Les noms de couches ne sont pas codés en dur : ils sont lus dans
`data/sources.json`, produit par la découverte GetCapabilities.

## Options examinées
- **Dalles LiDAR HD en téléchargement direct** : il n'existe pas de fichiers statiques. L'index WFS
  `IGNF_LIDAR-HD_METADONNEE:metadata` (data.geopf.fr/wfs/ows) donne les dalles 1 km et, pour chacune,
  une URL `url_mnt`/`url_mns` qui est un simple GetMap WMS-R GeoTIFF 2000×2000 (0,5 m). Donc même
  service que le WMS-R : on garde le WMS-R pour toute emprise ; l'index sert à détecter la couverture
  (0 entité = pas de LiDAR HD).
- **WMTS** pour l'ortho : max ~0,3 m/px (PM_0_19), tuiles 256 px à assembler ; WMS-R donne 0,2 m
  directement. WMTS gardé uniquement pour le fond de carte.
- **MNT/MNS** : WMS-R `image/x-bil;bits=32` (octets bruts, pas d'en-tête) ou `image/geotiff` float32 ;
  les deux sont identiques valeur pour valeur.

## Décision
| Besoin | Source |
|---|---|
| `dtm_near` | WMS-R `IGNF_LIDAR-HD_MNT_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93`, BIL float32, 0,5 m |
| `dsm_near` | WMS-R `IGNF_LIDAR-HD_MNS_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93`, idem |
| `dtm_fallback` / `far_dem` | WMS-R `ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES` (RGE ALTI, 1 m si dispo, sinon 5 m) |
| `ortho` | WMS-R `ORTHOIMAGERY.ORTHOPHOTOS` JPEG, 20 cm (`HR.ORTHOIMAGERY.ORTHOPHOTOS` = alias identique) |
| `ortho_fallback` | WMS-R `ORTHOIMAGERY.ORTHOPHOTOS.ORTHO-EXPRESS.<année la plus récente>` (couverture variable selon millésime) |
| `far_dem_fallback` | Copernicus GLO-30, COG sur S3 public, lecture partielle GDAL `/vsicurl/` |
| `panoramax` | STAC `https://api.panoramax.xyz/api/search?bbox=` (optionnel) |
| `basemap` | WMTS `GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2` (PM, png) ; repli tuiles OSM |

Zone de secours (sans LiDAR HD, avec RGE ALTI) : L93 `704200, 7059200, 704400, 7059400` (Lille).
Vérifiée : index WFS vide dans bbox+500 m ; couches LiDAR renvoient 100 % `-9999` ; RGE ALTI valide
(14–22 m).

## Conséquences / pièges
- **Nodata** : LiDAR HD = `-9999` ; RGE ALTI = `-99999` (BIL et GeoTIFF, y compris en mer). Convertir en NaN
  à la lecture. Les couches LiDAR ne retombent PAS sur RGE ALTI hors couverture : le repli est à
  déclencher par le client (index WFS ou fraction nodata).
- **Endianness BIL** : little-endian (`<f4`), vérifié contre GeoTIFF ; pas de réponse « grille » : tout
  contenu `text/xml` est une exception de service.
- **Limites** : 5010 px par côté max (5011 = erreur) ; viser ≤ 2048 px (4096² BIL ≈ 64 Mo, 24 s).
  Le serveur rééchantillonne : demander des pixels carrés au pas natif ; les nœuds LiDAR HD sont sur
  coordonnées entières (BBOX des dalles IGN décalée de +0,25 m).
- **Copernicus** : DSM (surface), pas sol nu ; altitudes EGM2008 (écart ≈ NGF-IGN69 < ~1 m), EPSG:4326, nodata absent.
- **Panoramax** : aucune photo à < 2 km du point test ; première 360° à ~5,3 km. Les assets d'image
  sont hébergés sur `panoramax.openstreetmap.fr`, hôte hors liste autorisée (injoignable depuis ce
  sandbox) : à arbitrer par l'orchestrateur (autoriser l'hôte ou ne servir que les métadonnées).
- LiDAR vs RGE ALTI sur la zone test : biais +0,27 m, RMSE 0,41 m, max 0,9 m (cohérents).
