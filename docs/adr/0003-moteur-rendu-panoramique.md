# ADR 0003 — Moteur de rendu panoramique et d'horizon

**Statut** : accepté (phase 2a, terrain synthétique ; complété en phase 4, données réelles)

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
| Phase 4, zone test réelle (MNS LiDAR 401 × 401 à 0,5 m), référence avec couleur, sans fond | **0,7 s** |
| idem + fond lancé sur far_dem 100 km à 50 m (4005²) | **3,3–3,5 s** |
| idem + cascade 5 km à 5 m puis 100 km à 50 m | **3,4–3,8 s** |
| Horizon cascade MNT 0,5 m + 5 m + 50 m, 3600 azimuts | **1,5 s** |
| `run_analysis` complet zone test (horizon, panoramas, images, heatmap, Panoramax, rapport) | **≈ 9–11 s** |
| Option 1 — pyvista 0.49 hors écran | **impossible dans le conteneur** |

Terrain du benchmark synthétique (`test_benchmark_400x400`) : grille 400 × 400 à 0,5 m,
z = 3·sin(x/17)·cos(y/23) + 0,02·x (ondulations ±3 m, pente 2 %), sans sursol ni relief lointain,
panorama 3600 × 500 **avec couleur** ; mesuré 0,6–0,9 s, garde-fou du test : **4 s** (marge ×4
pour machine chargée ; l'ancien garde-fou de 20 s ne détectait pas une régression ×10).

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
- FAR_HORIZON (phase 4) : sans `HorizonProfile` fourni, le même horizon progressif est lancé
  sur une **cascade de DEM** (`far_dems`, du plus fin au plus grossier, défaut
  `(*scene.mid_dems, scene.far_dem)`, ADR 0006) : chaque DEM ne sert qu'au-delà de l'emprise du précédent (et du bord de la
  scène), et ne remplit que les pixels restés « ciel » ; l'occlusion est exacte car un pixel
  ciel après une couche a une élévation supérieure à tout le relief plus proche. Profondeur par
  pixel, couleur hypsométrique + ombrage + perspective aérienne plafonnée (70 %), liseré de
  crête : le relief lointain est étagé et lisible. Avec un `HorizonProfile` fourni : silhouette
  (profondeur = distance de crête). Portée = portée de chaque DEM (`reach_distance`) sauf
  `far_max_distance_m`. Avertissement si le point de vue est hors de la grille de la scène.
  Couleur des anneaux : près de la scène (< 1 km), teinte de l'ortho (ou sa moyenne hors de
  son emprise) + ombrage, transition linéaire vers l'hypsométrie entre 1 et 5 km (raccord
  sans rupture de teinte scène / anneau intermédiaire).
- Azimuts en nord du quadrillage L93 (ADR 0001, amendement) ; conversions
  `vueterrain.viewshed.grid_to_true_azimuth` / `true_to_grid_azimuth`.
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
