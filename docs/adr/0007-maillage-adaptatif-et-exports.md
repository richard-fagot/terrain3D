# ADR 0007 — Maillage adaptatif du terrain et exports

Statut : accepté (phase 3).

## Contexte
Le terrain 3D doit garder 50 cm près des points de vue (là où l'analyse d'impact et l'œil regardent)
et rester léger au loin, sans trous aux raccords. Le MNS réel est très rugueux (canopée), donc
une décimation « par blocs » gagne peu.

## Options
1. Quadtree / blocs multi-résolution + jupes ou raccords de jonction : raccords à gérer à la main.
2. Décimation quadrique VTK (`decimate_pro`) : pas de garantie de pleine résolution dans la zone proche.
3. **TIN de Delaunay raffiné de façon gloutonne** (scipy, déjà requis) : conforme par construction.

## Décision
Option 3. Sommets aux centres de pixels. Tous les nœuds à moins de `near_radius` (60 m) d'un point
de vue sont conservés (erreur nulle) ; au-delà la tolérance verticale croît de 0 à `max_error`
(0,5 m) sur `transition` (= `near_radius`) mètres. On part d'un semis grossier (1 nœud sur 4) et on
insère, à chaque itération, le pire nœud par bloc 3×3 dont l'erreur dépasse la tolérance
(≈ 20 itérations de Delaunay). Les nœuds NaN ne sont jamais sommets ; les triangles qui recouvrent
des cellules NaN sont retirés. Aucune nouvelle dépendance. `decimate=False` donne la grille complète.
Trois repères d'axes : le GLB suit la norme glTF (Y haut : `(E, altitude, -N)`), OBJ/PLY restent Z haut.
Le JPEG q=90 est embarqué tel quel dans le GLB (sous-classe PIL pour éviter le ré-encodage de trimesh).
Les intersections rayon/maillage utilisent VTK (pyvista) : `trimesh.ray` exige `rtree`, non retenu.

## Mesures (zone test réelle 200 × 200 m, MNS 0,5 m, point de vue au centre)
- 320 000 triangles en grille complète -> **143 775** (45 %), 72 414 sommets.
- Erreur verticale max vs MNS aux nœuds (contrôle exact, tous les nœuds : voir ADR 0008) :
  **0,498 m** loin (paramètre 0,5), **0,000 m** à moins de 60 m ; RMS 4,5 cm. Tolérance « ±5 cm » (SPEC §7.2) garantie dans la zone pleine résolution (aux nœuds)
  et sur tout le GeoTIFF ; hors zone proche l'écart est borné par `max_error`.
- Temps : ~13 s de décimation (Python/qhull, croissance ≈ linéaire en nœuds lointains), export complet 18,5 s.
- La pose d'objets utilise le MNT : base = minimum du MNT sur l'emprise (objet jamais flottant,
  hypothèse prudente pour la visibilité).

## Conséquences
- Un gain plus fort exigerait un `max_error` plus élevé (canopée) ou un MNS lissé : paramètres exposés.
- Texture : ortho découpée sur l'emprise du maillage (= `bbox.snap`, ADR 0005), UV planaires.
