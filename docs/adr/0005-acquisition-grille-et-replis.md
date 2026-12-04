# ADR 0005 — Module d'acquisition : grille de sortie, replis, client HTTP

Statut : accepté (phase 2b).

## Contexte
`ElevationProvider` promet un raster couvrant `bbox.snap(resolution)`. Or la grille native IGN a
ses **centres** de pixel sur les multiples de `res` : ses **bords** sont en `(n + 1/2)·res` (ADR 0002),
alors que `Bbox.snap` place les bords sur les multiples de `res`. Rééchantillonner d'un demi-pixel
détruirait la fidélité (±1,35 m mesuré sur le MNT si l'alignement est faux).

## Décision
1. **Grille de sortie altimétrique = grille native alignée contenant `bbox.snap(res)`** (on s'écarte
   de `snap` d'un demi-pixel par côté, soit +1 pixel par axe : 401 × 401 pour la zone test à
   0,5 m). Aucun rééchantillonnage sur le chemin nominal : les valeurs sont celles du serveur
   (±1e-4 vs `data/samples/`). L'ortho (pas d'alignement natif connu) utilise exactement
   `bbox.snap(res)`. Implémenté dans `acquisition/grid.py::make_grid` (indices entiers, tuilage
   exact, assemblage par placement direct : pas de `rasterio.merge`, aucune couture).
2. **Replis** (consignés dans `Raster.provenance`, `fallback_used`, `nodata_fraction`, `notes`) :
   - MNT : LiDAR HD ; index WFS vide ou trous mesurés après téléchargement -> RGE ALTI, ré-échantillonné
     en bilinéaire sur la même grille **uniquement dans les trous**.
   - MNS : pas de repli de source ; absent -> MNT retourné avec la note « sursol inconnu » ;
     trous partiels -> comblés par le MNT, noté.
   - Ortho : repli Express si < 90 % de pixels non vides/blancs ; zones vides comblées par le repli.
   - Relief lointain : RGE ALTI (tuilé) ; trous (> 0,1 %, hors France ou côte) comblés par Copernicus
     GLO-30 (MNS, EGM2008, noté).
   - `acquire()` comble les trous résiduels du MNT/MNS par plus proche voisin (noté, refusé si > 50 %).
3. **Client HTTP unique** (`acquisition/http.py`) : liste blanche d'hôtes à un seul endroit, contrôlée
   avant chaque envoi et à chaque redirection ; retry exponentiel (429/5xx/réseau), ≤ 4 req/s,
   détection des exceptions OGC XML ; journal des hôtes. Copernicus est lu par GDAL `/vsicurl/`
   (requêtes HTTP range, hors httpx) : l'hôte est contrôlé et déclaré au journal via
   `note_external`, et un HEAD httpx préalable détecte les dalles absentes (404).
4. Cache disque `data/cache/` (`VUETERRAIN_CACHE`), clé sha256(service, couche, bbox de tuile, pas,
   format, taille), écriture atomique ; WFS en cache 7 jours, STAC 24 h.

5. **Raccord LiDAR/RGE ALTI** (`acquisition/blend.py`) : biais médian LiDAR − RGE sur les pixels
   LiDAR valides à ≤ 20 m de la limite des trous (≥ 30 px, sinon non corrigé), ajouté au RGE ;
   le résidu local lissé (fenêtre 2 m) du pixel LiDAR le plus proche est propagé dans le trou avec
   un poids `1 − d/10 m` (`distance_transform_edt`). Les pixels LiDAR valides ne changent jamais.
   Biais, écart-type et fondu sont consignés dans `Provenance.notes`. Mesuré sur la bbox
   725000,7032800,725200,7033200 : biais +0,80 m (σ 0,33 m), saut résiduel max 0,18 m.
6. **Copernicus en cache** : le tableau reprojeté (clé : grille cible, dalles, résolution) et les
   HEAD (404 compris) sont mis en cache ; un rejeu hors ligne ne fait ni requête ni accès GDAL.
   Les erreurs GDAL (`RasterioError`/`OSError`) deviennent des `AcquisitionError` (timeout GDAL 30 s).
7. **Validation avant cache** : BIL de la bonne taille, GeoTIFF/JPEG décodable, JSON valide ;
   une entrée invalide déjà en cache est ignorée et re-téléchargée.
8. Journal : `AcquisitionResult.hosts_contacted` est le delta de l'appel ; les accès GDAL sont
   inscrits au journal (méthode « GDAL ») et comptés dans `request_count`.
9. **Panoramax** : au plus `max_candidates` (5) téléchargements d'asset par API ; un refus (asset
   hors liste blanche, redirection, image illisible) est mémorisé en cache par identifiant de
   photo et compte dans la limite, donc un rejeu n'émet aucune requête ; erreur de transport =
   arrêt immédiat (`NetworkUnavailableError`, plus de boucle sur les points de vue) ; les écarts
   sont résumés en une ligne de `warnings`. Mesuré à Lille : 7 requêtes au 1er lancement, 0 ensuite.
10. **Copernicus** : une dalle en échec (erreur GDAL) n'abandonne pas les autres ; le résultat
    partiel n'est pas mis en cache et l'échec est noté dans la provenance.
11. **Cascade par défaut** (ADR 0006) : `far_dem` 100 km (25 m ≤ 50 km, 50 m au-delà) + anneau
    `mid_dems` de 2 km à 5 m. Le MNS de l'anneau est téléchargé à 1 m puis réduit par maximum de
    blocs 5×5 (`get_mid_dem`) : le WMS à 5 m lisse la canopée de ≈ 36 %.

## Conséquences
- Les consommateurs ne doivent pas supposer `raster.bbox == bbox.snap(res)` mais `⊇`.
- MNT et MNS d'une même requête partagent exactement la même grille (exigence `TerrainScene`).
- Aucune nouvelle dépendance (httpx, rasterio, scipy, shapely, pyproj, Pillow déjà présents).
