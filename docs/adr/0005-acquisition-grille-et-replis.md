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

## Conséquences
- Les consommateurs ne doivent pas supposer `raster.bbox == bbox.snap(res)` mais `⊇`.
- MNT et MNS d'une même requête partagent exactement la même grille (exigence `TerrainScene`).
- Aucune nouvelle dépendance (httpx, rasterio, scipy, shapely, pyproj, Pillow déjà présents).
