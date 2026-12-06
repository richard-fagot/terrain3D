# ADR 0008 — Contrôle exact du maillage, trous NaN et critère §7.2

Statut : accepté (phase 3, passe de finition). Complète l'ADR 0007 (maillage adaptatif).

## Décisions
1. **`vertical_error` est exact** : chaque nœud valide de la grille est localisé dans les triangles du
   maillage lui-même (barycentriques vectorisés sur la boîte englobante de chaque triangle,
   `terrain/mesh.py::_rasterize`). Plus de second Delaunay (nœuds cocirculaires => triangulation
   différente, seulement 28 % des nœuds contrôlés). `metadata.json -> mesh` contient `checked_nodes`
   (= `valid_nodes`), `uncovered_valid_nodes`, `nan_nodes_covered`, `max_error_m`, `rms_error_m`,
   `max_error_near_m`.
2. **NaN** : les voisins valides d'un NaN sont des sommets forcés ; tout triangle qui contient un nœud
   NaN est rejeté ; les nœuds valides alors découverts sont forcés (avec leurs voisins) et le
   raffinement d'erreur reprend (≤ 8 passes). Grille complète : un triangle est gardé si ses 3
   sommets sont valides (une cellule à 1 NaN garde 1 triangle sur 2). Résultat testé
   (`tests/test_terrain_nan.py` : 1 % de NaN dispersés, trou rectangulaire, bande diagonale) :
   0 NaN recouvert, 0 nœud valide perdu, tous les nœuds contrôlés, erreur ≤ `max_error`.
   Seuls les nœuds valides **isolés** (sans triangle élémentaire valide) pourraient manquer.
3. **Critère §7.2 (±5 cm) évalué AUX NŒUDS** (centres de pixels du MNT/MNS). GeoTIFF : égalité à la
   dalle source. Maillage : zone pleine résolution, erreur nulle ; au-delà, bornée par `max_error`.
   **Entre les nœuds**, l'interpolation triangulaire diffère de l'interpolation bilinéaire
   (jusqu'à ≈ 0,30 m sur le MNS réel rugueux, ≈ 6 % des points > 5 cm) : attendu, hors critère.
   Les tests comparent MNT et MNS à une référence indépendante (`data/samples/*_lidar_0m5.tif`
   lus par rasterio). Graine des tirages : `20260401` (tests/test_export.py, test réseau).
4. Œil et maillage : l'œil est posé sur le MNT (`ground_z`) alors que le maillage affiché est le
   MNS ; sous un arbre ou un toit la caméra est dans la surface. `metadata.json` donne
   `dsm_minus_dtm_m` par point de vue et `import_blender.py` affiche un avertissement si > hauteur d'œil.
5. Pose des objets : `base_z` = min du MNT sur une grille régulière (pas ≤ res/2) de l'emprise
   orientée (cylindre = disque + centre). Le point cliqué / saisi est le centre de l'emprise.
   *Addendum (post-livraison)* : règle désormais commune à toute la chaîne. L'analyse
   (`viewshed.render.place_object`) et la carte de chaleur (minimum du MNT sur l'emprise de
   chaque candidat) utilisaient l'altitude au centre ; écart ≤ pente × demi-diagonale
   (≈ 0,27 m pour un abri 3 × 2 m à 15 %), désormais nul entre vues, score et exports.
6. Attributions aussi dans `terrain.jpg` (commentaire JPEG + EXIF ImageDescription/Copyright) et
   `terrain.ply` (lignes `comment`, ASCII). `ortho.tif` reçoit une bande alpha si des pixels sont
   vides (triplets exactement noirs ou blancs).

## Chiffres exacts (zone test réelle 200 × 200 m, MNS 0,5 m, point de vue au centre, rayon 60 m)
- 160 801 nœuds valides, **160 801 contrôlés**, 0 non couvert, 0 NaN recouvert.
- 143 775 triangles (45 % des 320 000), 72 414 sommets.
- Erreur verticale : **max 0,498 m** (paramètre 0,5), **RMS 4,5 cm**, **0 m** dans le rayon de 60 m.

## Performance
Décimation sur 500 × 500 m (1 001 × 1 001 nœuds, MNS réel dallé 3×3, point de vue au centre) :
- défaut (`near_radius=60`, `max_error=0,5`) : **46 s**, 369 227 triangles ;
- `near_radius=40`, `max_error=1,0` : **26 s**, 232 652 triangles.
Sous la barre des 60 s ; le coût est ~linéaire en nœuds lointains (itérations de Delaunay).
Recommandation UI : au-delà de ~400 m de côté, proposer `max_error=1,0` (ou `decimate` plus
agressif). Aucune optimisation supplémentaire jugée nécessaire.
