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
