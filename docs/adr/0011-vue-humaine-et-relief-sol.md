# ADR 0011 — Vue humaine du secteur et relief « sol nu » par défaut

**Statut** : accepté (retour utilisateur après la phase 7)

## Contexte
Retour utilisateur : le panorama 360° (`panorama_avant/apres.png`, −20°…+30°) et la bande
« zoom secteur » (−4°…+6°, ×3) ne lui servent pas. Il veut, par point de vue, l'image la plus
proche de ce que voit une personne à hauteur d'œil qui tourne la tête d'un bord à l'autre du
secteur d'intérêt. Il ne s'intéresse qu'au relief du sol : depuis un point de vue collé à une
maison (session réelle, œil 1,10 m), le MNS faisait de la maison un mur et l'anneau MNS 5 m
hérissait le paysage de bosquets.

## Décision
**Vue humaine** (`viewshed/view.py`, `analysis/images.human_view_image`) :
- **Projection cylindrique équidistante** : 1 px = 0,045° sur les deux axes (≈ 2000 px pour 90°).
  Horizon droit, verticales verticales, échelle angulaire uniforme : la hauteur apparente d'un
  objet se lit directement et reste comparable d'un bord à l'autre. Une projection
  rectilinéaire (perspective d'appareil photo) étire les bords en 1/cos² : ×1,33 à 30° du centre,
  ×2 à 45°, ×4 à 60° ; au-delà d'environ 60° de champ elle déforme fortement les objets en bord
  d'image et devient impossible à 180°. Or les secteurs font couramment 80–120°.
- **Cadrage** : secteur [az_start, az_end] (passage par le nord géré) + marge de 5° de chaque côté
  (`view_margin_deg`) ; plafonné à 360°. Sans secteur : 90° centrés sur l'azimut du premier objet
  visible (panorama 360° avec objets), sinon plein sud (comme `import_blender.py`).
- **Champ vertical** par défaut **−20° … +25°** (`view_el_min_deg`, `view_el_max_deg`) : le sol
  jusqu'à ~3 m devant soi (œil 1,10 m) et assez de ciel pour un cadrage naturel ; validé
  min < 0 < max, bornes ±60°.
- **Moteur** : le même `RayMarchRenderer` (ADR 0003) sur une `PanoramaSpec` partielle
  (`az_start_deg`/`az_span_deg`, déjà respectés : test `test_partial_render_matches_full_columns`,
  colonnes identiques au rendu 360°) ; seules les colonnes utiles sont rendues.
- **Style « naturel »** (`RenderStyle`, `NATURAL_STYLE`) : ortho interpolée bilinéairement (pas
  de gros pixels au premier plan), ombrage doux (0,8 + 0,35·ombrage), ciel en dégradé
  exponentiel, perspective atmosphérique bleutée (distance caractéristique 22 km, plafond 78 % :
  les Pyrénées à 60–100 km restent lisibles), teinte hypsométrique désaturée au loin, **pas de
  liseré de crête** (la brume suffit à séparer les plans). Le panorama 360° d'analyse garde son
  style (`PANORAMA_STYLE`) mais n'est plus colorisé ni exporté en PNG.
- **Sorties** : `vue_<pv>_avant.png`, `vue_<pv>_apres.png`, `vue_<pv>_diff.png` (si objets),
  suffixe `_s2`, `_s3`… pour les secteurs suivants ; clés `vue_avant[_s2]:<pv>` etc. de
  `AnalysisResult.files` ; cadrages dans `AnalysisResult.view_frames`. Bandeau discret en bas
  (graduations d'azimut, N/NE/…, titre court, attributions) ; métadonnées PNG `Copyright`,
  `Relief`, `Title`. Les PNG 360° et le zoom secteur ne sont plus produits ; `panorama_buffers.npz`
  et l'horizon (CSV/PNG) sont conservés.

**Relief** (`relief` ∈ {`"sol"`, `"sursol"`}, défaut **`"sol"`**) :
- `"sol"` : rendu, métriques et heatmap sur une scène dérivée où MNS := MNT
  (`bare_earth_scene`) ; l'ortho y est « dé-toitée » (pixels sur sursol, masque élargi de 0,6 m,
  remplacés par le sol le plus proche lissé) pour ne pas plaquer un toit sur le sol. Le pipeline
  acquiert l'anneau intermédiaire en **MNT** (`mid_surface="dtm"` : RGE ALTI/LiDAR MNT 5 m
  interpolé par le service, pas de maximum de blocs, qui n'a de sens que pour la canopée). Le
  relief lointain (Copernicus/RGE ALTI 50 m) est inchangé.
- **Exclusion « sursol » de la heatmap conservée sur le vrai MNS** (`exclusion_scene`) : on ne
  pose pas un abri sur un toit ni dans un arbre.
- `"sursol"` : comportement antérieur. L'avertissement « sous la canopée » n'est émis qu'en
  sursol. Le mode entre dans `scene_key` (via la surface effective de l'anneau) et dans
  `session_digest` (champ de `PipelineOptions`) ; il est écrit dans `metadata.json` (`relief`),
  le rapport et les PNG.

## Mesures (zone de la session utilisateur, 40 × 93 m, pv1 œil 1,10 m, secteur 135–215°)
| Étape | Temps |
|---|---|
| Vue 2000 × 1000 px (cascade MNT 0,5 m + MNT 5 m sur 2 km + 50 m sur 100 km), avant + après + PNG | 3,3 s |
| Panorama 360° d'analyse 3600 × 500 sans couleur | 2,3 s |
| `run_analysis` complet (horizon, panorama, vue, rapport) | 7,5 s |
| `vueterrain run` complet, anneau MNT déjà en cache HTTP | 13,4 s |

## Conséquences
- Les métriques et la heatmap en relief « sol » surestiment l'impact là où des arbres masquent
  réellement l'objet : choix explicite de l'utilisateur, rappelé dans le rapport.
- Les exports 3D (GLB/OBJ, `mns.tif`) ne changent pas avec le mode de relief.
- Le premier plan reste limité par l'ortho 20 cm (flou à moins de 2 m) et l'anneau 5 m n'a pas
  d'ortho (teinte paysagère puis hypsométrique) : pas de texture de champs au-delà de la zone.
  **Levé par l'ADR 0012** (ortho 2 m de l'anneau, raccord progressif) ; les objets sont depuis
  ombrés par face (soleil 200°/45°, ambiante, contour fin), voir ADR 0012 § Rendu.
