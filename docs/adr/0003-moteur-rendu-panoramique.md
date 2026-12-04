# ADR 0003 — Moteur de rendu panoramique et d'horizon

**Statut** : accepté (phase 2a, terrain synthétique)

## Contexte
SPEC §3–4 : panorama équirectangulaire 360° (0,1°/px, −20°…+30°, soit 3600 × 500) avec buffers
profondeur / ID / couleur, rendu avec objets, heatmap sans rendu par position, et horizon
lointain (3600 rayons, courbure + réfraction). Objectif : quelques secondes sur une grille MNS
400 × 400 à 0,5 m. Deux options imposées par la SPEC : rendu hors écran pyvista/VTK, ou lancer
de rayons numpy/numba sur le MNS.

## Options
1. **pyvista hors écran** : maillage MNS + 6 vues cubiques (≥ 900 px par face pour 0,1°/px),
   lecture du z-buffer, ré-échantillonnage équirectangulaire, passe d'ID par couleurs plates.
2. **Lancer de rayons numpy sur la grille** (« horizon progressif ») : par colonne d'azimut,
   échantillonnage du MNS le long du rayon horizontal, maximum courant de l'élévation
   apparente ; le premier échantillon où ce maximum dépasse l'élévation d'un pixel est la
   première surface vue (occlusion exacte, équivalente à un z-buffer en angle). Tout le
   panorama est rempli par **un seul `searchsorted`** sur les colonnes concaténées (clés
   décalées de 10 rad par colonne), puis interpolation linéaire entre deux échantillons pour
   la distance. Objets : intersection analytique rayon/boîte orientée (dalles) et
   rayon/cylindre, limitée à la fenêtre angulaire de l'objet, comparée à la profondeur.
3. Option 2 compilée avec numba.

## Benchmark (conteneur 4 vCPU, numpy 2.5, Python 3.13 ; `tests/test_viewshed.py::test_benchmark_400x400`)
| Cas | Temps |
|---|---|
| Option 2 — référence 3600 × 500, MNS 400 × 400 à 0,5 m (≈ 570 échantillons/rayon), sans couleur | **0,56 s** |
| Option 2 — idem avec couleur (ombrage + teinte par classe + brume) | **0,65–0,88 s** |
| Option 2 — composition de 5 objets sur la référence (`composite_objects`) | 0,008 s |
| Horizon : 3600 rayons × 50 km sur DEM 25 m (4000 × 4000), ≈ 2400 échantillons/rayon | **1,0 s** |
| Heatmap : 40 000 positions (grille 200 × 200 m pas 1 m), 1 PV, + 5 validations | **1,7 s** |
| Option 1 — pyvista 0.49 hors écran | **impossible dans le conteneur** |

Option 1 : `Plotter(off_screen=True)` échoue (« bad X server connection », « Failed to load
EGL », « libOSMesa not found ») : le conteneur n'a ni X, ni EGL, ni OSMesa, et l'installation
de paquets système n'est pas autorisée. Même disponible, elle imposerait 6 rendus ≥ 900² +
ré-échantillonnage, une passe d'ID séparée, des approximations de profondeur (z-buffer non
linéaire) et une dépendance GPU/OpenGL chez l'utilisateur. Option 3 : inutile à ce stade
(objectif atteint d'un facteur ~5 sans numba) ; `numba` reste dans l'extra `fast`.

## Décision
Option 2, numpy pur (`vueterrain.viewshed.RayMarchRenderer`, `vueterrain.horizon.RayHorizonComputer`).
- Pas d'échantillonnage le long des rayons : `clip(d·Δaz, res/2, res)` (fin près, suit l'écart
  latéral entre rayons, plafonné à la résolution du DEM pour ne pas sauter de crête).
- Correction `h − d²(1−k)/(2R)` (k = 0,13, R = 6 371 km) appliquée au MNS proche aussi (gratuit).
- FAR_HORIZON : `HorizonProfile` fourni ou calculé sur `scene.far_dem` en ignorant la zone
  proche (`min_distance_m` = distance au bord de la scène) ; profondeur = distance de crête.
- Classe ABOVE_GROUND si MNS − MNT > `ABOVE_GROUND_THRESHOLD_M` au point touché.
- Rendu avec objets = rendu de référence + `composite_objects` (exact, sans re-rendu du
  terrain) ; c'est aussi la « validation par rendu complet » de la heatmap.
- Heatmap : projection des 8 coins (azimuts déroulés autour du centre → passage 0/360),
  rastérisation colonne par colonne entre l'enveloppe des arêtes du dessus et celle du
  dessous, occlusion par `profondeur_ref > borne inférieure de la distance à l'objet`,
  accumulation vectorisée (`bincount`). Écart au rendu exact sur 200 positions tirées au
  hasard : corrélation 0,9997, erreur absolue moyenne 0,03 point, max 1,8 point.

## Conséquences / limites
- Terrain = champ de hauteur 2,5D : pas de surplombs (ponts, auvents, dessous d'arbres).
- Les pixels plus fins que le pas d'échantillonnage ne sont pas sur-échantillonnés
  (pas d'anticrénelage) ; les arêtes d'objet sont exactes au centre de pixel près.
- MESH : rendu par sa boîte englobante (en attendant un lancer de rayons sur triangles).
- Heatmap : bords des faces approchés par des segments en (az, él) (le bombement d'une arête
  haute vue de près est ignoré) ; cylindre traité par sa boîte englobante.
