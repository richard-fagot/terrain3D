# ADR 0006 — Portée et résolution du relief lointain (horizon)

**Statut** : acceptée (gate phase 4) — mise en œuvre de l'acquisition confiée à `acquisition/`

## Contexte
SPEC : horizon « jusqu'à 30–50 km ». Zone test (Haute-Garonne, 43,22 N) : la chaîne pyrénéenne
est à 45–80 km au sud. Mesures sur la zone test (PV 550100, 6237800, œil 1,10 m) :

| Crête | Portée 50 km (25 m) | Portée 100 km (50 m) |
|---|---|---|
| Mont Valier (2838 m), 188,3° | 2,82° à 47,7 km | idem (calc. analytique 2,85°) |
| Montcalm / Estats (3143 m), ≈164° | coupé : 1,96° à 49,8 km (bord) | **2,20° à 64,8 km** (analytique 2,25°) |
| Secteur 120°–135° | 0,86° à 48,5 km (bord) | **1,45° à 67,4 km** |
| Secteur 210°–225° | 2,22° (relief proche) | **2,41° à 50,5 km** |

À 50 km, l'horizon est tronqué sur une large part du secteur (crêtes « collées » au bord).

## Décision
**100 km à 50 m + anneau intermédiaire MNS 5 m sur ≈ 2 km** (`TerrainScene.far_dem` et
`TerrainScene.mid_dems`) ; cascade de rendu et d'horizon = `(*scene.mid_dems, scene.far_dem)`.

- Portée par défaut **100 km à 50 m** (4005² px, 64 Mo float32 ; 45 s au premier
  téléchargement, cache ensuite ; RGE ALTI + Copernicus au-delà de la frontière). Minimum 50 km.
  À 50 m, l'erreur de lissage d'une crête à ≥ 30 km reste < 0,1° (taille d'un pixel de panorama).
- **Anneau intermédiaire** : MNS LiDAR HD rééchantillonné à 5 m sur ≈ 2 km (repli RGE ALTI
  5 m, alors sol nu : végétation absente, signalé dans le rapport) pour le relief proche hors
  scène, où 50 m serait trop grossier (une butte à 500 m serait représentée par des mailles de
  5,7° d'ouverture). Phase 4 : prototype RGE ALTI 5 m sur 5 km (2001², 6 s), passé
  explicitement par `run_analysis(far_dems=[mid, far])` ; horizon par `combined_horizon`.
- Les DEM grossiers sont du sol nu (RGE ALTI) ; Copernicus (au-delà de la frontière) est un MNS.

## Conséquences
- Domaine : `TerrainScene.mid_dems` (fait) ; `acquire()` remplit `mid_dems` et `far_dem`
  (100 km, 50 m) — tâche de l'agent d'acquisition. Le rendu et `run_analysis` utilisent la
  cascade par défaut sans paramètre.
- Le CSV d'horizon est calculé sur MNT de la scène → `mid_dems` → `far_dem` ; son en-tête
  décrit la cascade effective et la nature (MNS/MNT) de chaque anneau.
- Rendu du fond : +2,7 s par panorama (3,5 s au total) ; horizon : 1,5 s.

## Mise en œuvre de l'acquisition (phase 2b bis)
Paramètres de `acquire()` : `far_radius_m = 100_000` (`DEFAULT_FAR_RADIUS_M`), `far_resolution`
(défaut adaptatif : 25 m jusqu'à 50 km de rayon, 50 m au-delà), `mid_radius_m = 2000` (0 = pas
d'anneau), `mid_resolution = 5`, `mid_surface = "dsm" | "dtm"`. Étape de progression « relief
intermédiaire ». L'anneau est le rectangle `bbox.buffer(mid_radius_m)` (il recouvre la scène
proche : la cascade prend le DEM le plus fin disponible). Hors couverture LiDAR : RGE ALTI 5 m en
entier ; trous partiels : comblés par le sol nu (RGE ALTI via le MNT) ; les deux cas sont signalés
dans `Provenance.notes` et par l'avertissement « anneau intermédiaire sans sursol ».

### Le WMS lisse la canopée : mesure et choix
Mesure (zone test, 1 km², 9,2 % de pixels avec MNH > 3 m, 5 531 blocs 5 m avec sursol),
hauteur de canopée par bloc de 5 m comparée au **maximum** du MNS natif 0,5 m du bloc :

| Méthode | MNH moyen | Moyenne des 1 % plus hauts | Blocs sous-estimés de > 2 m |
|---|---|---|---|
| MNS natif 0,5 m, max par bloc 5 m (référence) | 10,45 m | 23,99 m | — |
| WMS direct à 5 m | 6,68 m (−36 %) | 18,6 m (−22 %) | 69 % |
| WMS direct à 2 m | 8,70 m | 22,0 m | 28 % |
| WMS à 1 m puis **maximum 5×5** | 9,91 m (−5 %) | 23,6 m (−2 %) | 5 % |

Le serveur moyenne la canopée (équivalent d'une moyenne de bloc) : une haie de 8 m devient
5 m, ce qui ouvre artificiellement la vue entre 0,1 et 2 km. **Choix : MNS à 1 m (WMS) puis
réduction à 5 m par maximum de blocs** (`grid.subdivide` + `grid.reduce_max`, les blocs
recouvrent exactement les pixels 5 m). Coût mesuré sur la zone test (anneau de 2 km, 841² px
à 5 m, 4 205² px à 1 m) : ≈ 18 s et ≈ 71 Mo de cache à froid, 0,4 s et 0 requête à chaud
(×25 en volume par rapport à 5 m direct : ≈ 3 Mo). Le téléchargement natif 0,5 m (×100) n'a
pas été retenu : le gain de fidélité (−5 % → 0 %) ne justifie pas ≈ 280 Mo.
Pour l'ortho et le sol nu, la moyenne WMS reste acceptable (terrain lisse).

### Panoramax dans `acquire()` 
Au plus 5 candidats par API, refus « asset hors liste blanche » mémorisé en cache par photo,
arrêt immédiat si le réseau est absent, une seule ligne d'avertissement.
