# ADR 0004 — Métriques et score d'impact visuel (0–100)

**Statut** : accepté (phase 2a) — implémentation `vueterrain.viewshed.metrics`

## Contexte
SPEC §4.3 : angle solide, emprise angulaire, % de paysage masqué, % de ligne d'horizon masquée,
pondération par secteur d'intérêt, score 0–100 paramétrable (`ImpactParams`). Le même score doit
être calculable par lecture des buffers pour la heatmap (des dizaines de milliers de positions)
et moyenné entre points de vue.

## Définitions (pixel (r, c), Ω_r = `pixel_solid_angle()[r]`, w_c = `Viewpoint.sector_weight(az_c)`)
- **Pixels de l'objet** : `with_objects.ids == 100 + i` (donc uniquement les parties visibles).
- **Angle solide** Ω = Σ Ω_r ; **Δaz** = plus petit arc circulaire contenant les colonnes (gère
  0/360) ; **Δél** = (ligne max − ligne min + 1)·Δél_pixel.
- **Paysage** L (sur la *référence*) : profondeur > `landscape_depth_m` (150 m) ou SKY ou FAR_HORIZON.
- **Ligne d'horizon** de la référence : par colonne, première ligne non-ciel r_s (> 0) ; elle est
  masquée si l'objet couvre r_s − 1 et r_s.
- `landscape_masked_frac` = Σ_{obj∩L} wΩ / Σ_L wΩ (dénominateur : tout le paysage pondéré du
  panorama de référence ; avec des secteurs, la pondération le restreint de fait aux secteurs).
- `horizon_masked_frac` = Σ_{colonnes masquées} w / Σ_{colonnes avec ligne d'horizon} w.
- `sector_weight_mean` = Σ wΩ / Σ Ω sur les pixels de l'objet.

## Score
Trois grandeurs **absolues** pondérées secteur :
Ω_w = Σ_obj wΩ, Ω_Lw = Σ_{obj∩L} wΩ, H_w = Σ_{col. masquées} w·Δaz (degrés).

    C_s = min(1, Ω_w / Ω_sat)      C_l = min(1, Ω_Lw / Ω_sat)      C_h = min(1, H_w / H_sat)
    score = 100 · (w_l·C_l + w_h·C_h + w_s·C_s) / (w_l + w_h + w_s)

Défauts : w_l = 0,5, w_h = 0,3, w_s = 0,2, Ω_sat = 0,05 sr (≈ carré de 12,8°), H_sat = 10°
(paramètre `horizon_saturation_deg` de `PanoramaImpactEvaluator`, faute de champ dans
`ImpactParams`). Exemple : abri 3 × 2 m, 2 m de haut, face à 10 m sur un plan : Ω = 0,059 sr,
paysage masqué 0,029 sr, horizon 17° → score 79.

## Justification
- Les fractions (`*_frac`) sont rapportées pour l'interprétation, mais le score utilise des
  grandeurs absolues : rapporté au paysage total (≈ 3 sr dans la bande −20/+30°), un abri ne
  masque que ~0,1 % et le score serait illisible ; rapporté aux secteurs, le score dépendrait de
  leur largeur (un secteur étroit gonflerait l'impact) et ne serait pas comparable entre PV —
  or la heatmap moyenne des scores entre PV.
- Saturation linéaire : lisible, monotone, bornée ; un objet invisible ou hors secteur (w = 0)
  donne exactement 0. C_l ≤ C_s par construction (le masquage de paysage « coûte » en plus).
- Le paramètre `ImpactParams.sector_falloff_deg` n'est pas utilisé : chaque `Sector` porte son
  propre `falloff_deg` (proposition : le retirer ou l'utiliser comme défaut à la création).

## Conséquences
Score et heatmap partagent `ReferenceStats` et la même formule (`impact_score`,
`impact_score_array`). Changer les poids ou saturations ne nécessite aucun re-rendu.
