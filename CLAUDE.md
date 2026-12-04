# VueTerrain — consignes projet

Terrain 3D texturé (IGN LiDAR HD + BD ORTHO) et analyse d'impact visuel d'objets.
Spécification complète : `docs/SPEC.md`. Plan et statut : `docs/PLAN.md`. Décisions : `docs/adr/`.

## Commandes
- Installer : `uv sync` (option `uv sync --extra fast` pour numba)
- Tests : `uv run pytest` (les tests réseau sont exclus ; `uv run pytest -m network` pour les lancer)
- Lint : `uv run ruff check . && uv run ruff format --check .`
- Types : `uv run mypy`
- CLI : `uv run vueterrain --help` · UI : `uv run vueterrain ui` (force télémétrie off, ADR 0009)
- Note : si `uv` avertit sur `UV_NATIVE_TLS`, faire `unset UV_NATIVE_TLS` (sans conséquence).

## Règles
- **100 % gratuit, sans clé** : hôtes autorisés = `data.geopf.fr`, Copernicus DEM sur AWS open data
  (`copernicus-dem-30m.s3*.amazonaws.com`), Panoramax (`api.panoramax.xyz`, `panoramax.ign.fr`, assets sur `panoramax.openstreetmap.fr`),
  tuiles OSM (`tile.openstreetmap.org`). Aucun autre hôte réseau dans le code.
  Côté navigateur uniquement (UI) : CDN de Leaflet/jQuery (`cdn.jsdelivr.net`,
  `cdnjs.cloudflare.com`, `code.jquery.com`) ; télémétrie Streamlit désactivée (ADR 0009).
- Ne jamais coder en dur un nom de couche IGN : lire `data/sources.json` (produit par la découverte
  GetCapabilities) ; la découverte est rejouable.
- Altimétrie : uniquement des formats flottants (BIL float32 / GeoTIFF float32), jamais PNG/JPEG.
- `domain/` = modèles purs, sans I/O. Les autres modules en dépendent, jamais l'inverse.
  Toute modification d'interface de `domain/` passe par l'orchestrateur.
- Toute bibliothèque supplémentaire ou décision structurante → ADR courte dans `docs/adr/`.
- Tests : TDD, terrain synthétique d'abord ; tests réseau marqués `@pytest.mark.network`.
- Code et docstrings en français ou anglais, identifiants en anglais. Lignes ≤ 100 caractères.
- Attributions obligatoires (UI + métadonnées d'export) : « © IGN – Licence Ouverte Etalab 2.0 »,
  « © contributeurs OpenStreetMap », « Panoramax – CC-BY-SA 4.0 », « Copernicus DEM © DLR/Airbus ».

## Conventions géométriques (cf. ADR 0001)
- Monde : Lambert-93 EPSG:2154, mètres ; altitudes NGF-IGN69.
- Local (maillages) : origine au centre de la bbox, X est, Y nord, Z haut ; origine dans les métadonnées.
- Raster : ligne 0 = nord, colonne 0 = ouest, pixels carrés ; nodata = NaN.
- Azimut : degrés depuis le nord, sens horaire. Élévation : degrés au-dessus de l'horizontale.
- Panorama : colonne 0 = azimut 0 (nord), croissant vers la droite ; ligne 0 = élévation max.
  Buffers : `depth` (m, +inf = ciel), `ids` (`SurfaceClass`, objet i = 100 + i), `color` RGB.

## Zone test (§7)
- Point : 43.223504 N, 1.156199 E (Haute-Garonne) = L93 (550114.3, 6237783.3).
- Bbox test : `550000, 6237700, 550200, 6237900` (EPSG:2154, 200 m × 200 m).
- Zone de secours (sans LiDAR HD, RGE ALTI seul) : `704200, 7059200, 704400, 7059400` (Lille), voir `data/sources.json`.

## État
Phases 0 à 7 terminées (revue finale validée). Voir `docs/PLAN.md` (journal, dette reportée).
