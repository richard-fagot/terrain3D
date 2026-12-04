# ADR 0006 — Portée et résolution du relief lointain (horizon)

**Statut** : proposé (phase 4) — à reprendre dans `acquisition` (défaut `DEFAULT_FAR_RADIUS_M`)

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
- Portée par défaut **100 km à 50 m** (4005² px, 64 Mo float32 ; 45 s au premier
  téléchargement, cache ensuite ; RGE ALTI + Copernicus au-delà de la frontière). Minimum 50 km.
  À 50 m, l'erreur de lissage d'une crête à ≥ 30 km reste < 0,1° (taille d'un pixel de panorama).
- **Cascade** : DEM intermédiaire 5 km à 5 m (2001², 6 s) pour le relief proche hors scène
  (0,1–5 km), où 50 m serait trop grossier (une butte à 500 m est sous-échantillonnée de 5,7°
  par pixel de DEM). `run_analysis(far_dems=[mid, far])`, horizon par `combined_horizon`.
- Les DEM grossiers sont du sol nu (RGE ALTI) ; Copernicus (au-delà de la frontière) est un MNS.

## Conséquences
- Proposition à l'orchestrateur : `acquire(far_radius_m=100 km)` par défaut avec
  `far_resolution=50` si `far_radius_m > 50 km`, et un champ `TerrainScene.mid_dem` (ou
  `far_dems: tuple[Raster, ...]`) pour porter la cascade sans paramètre supplémentaire.
- Rendu du fond : +2,7 s par panorama (3,5 s au total) ; horizon : 1,5 s.
