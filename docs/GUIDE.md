# Guide utilisateur VueTerrain

Ce guide suit le parcours complet : délimiter une zone, générer le terrain, poser un point de vue
et un secteur, poser un objet, analyser, puis lire le rapport et ouvrir le terrain dans un
logiciel 3D. L'installation est décrite dans le [README](../README.md) ; la référence complète des options de
l'interface et de la ligne de commande est dans le README (« Interface web », « Ligne de
commande »).

## 1. Démarrer

```bash
git clone https://github.com/richard-fagot/terrain3D.git && cd terrain3D
uv sync
uv run vueterrain ui
```

`vueterrain ui` marche depuis n'importe quel répertoire et désactive la télémétrie Streamlit.
Variante, depuis la racine du dépôt uniquement : `uv run streamlit run src/vueterrain/app/main.py`.

Aucune clé d'API ni compte n'est nécessaire. Le premier lancement télécharge les données (LiDAR HD,
orthophoto, relief lointain) et les met en cache.

## 2. Interface web

Le parcours complet, dans l'ordre :

1. **Tracer la zone.** Dans le mode « Dessiner la zone » (défaut), choisir l'outil rectangle de la
   carte (icône carré) et tracer le rectangle. La surface s'affiche sous le panneau. Si le côté
   dépasse la limite (500 m par défaut, « Côté max de la zone » dans les réglages), le bouton de
   génération reste désactivé.
2. **Générer le terrain.** Cliquer sur « Générer le terrain » et attendre les étapes (altimétrie,
   ortho, relief intermédiaire, relief lointain, maillage, exports). Le premier calcul télécharge
   les données ; les suivants utilisent le cache. Cliquer sur « Télécharger GLB » pour obtenir le
   terrain texturé.
3. **Poser le point de vue.** Passer en mode « Point de vue » et cliquer sur la carte, dans la zone.
   Régler avant le clic la hauteur d'œil (« Assis (1,10 m) » par défaut, « Debout (1,65 m) » ou
   « Personnalisée ») et le secteur d'intérêt (curseur des azimuts, case « Secteur franchissant le
   nord », case « Azimuts en nord vrai »).
4. **Poser l'objet.** Passer en mode « Objet », choisir le type (catalogue ou import glTF/GLB/OBJ),
   régler les dimensions, la rotation et la couleur, puis cliquer sur la carte. L'altitude est prise
   sur le MNT.
5. **Analyser.** Choisir éventuellement l'objet de la carte de chaleur, puis cliquer sur « Analyser
   l'impact visuel ». Les résultats (vues humaines avant/après, métriques, carte de chaleur, avertissements)
   apparaissent sous « Résultats », avec les téléchargements (GLB, OBJ, GeoTIFF, script Blender,
   `rapport.html`, `session.json`).
6. **Sauvegarder la session.** « Enregistrer la session (JSON) » télécharge le fichier, qui peut
   ensuite être rechargé ou donné à la ligne de commande (`--session`).

Le panneau « Vue et relief » (barre latérale) choisit le relief (« Sol nu » par défaut, ou « Avec
arbres et bâti (MNS) »), le champ vertical de la vue (−20° à +25° par défaut) et la marge latérale
autour du secteur (5°). Chaque vue « Avant » / « Après » s'affiche en pleine largeur, avec un
bouton « Télécharger la vue (après) ».

Points de vigilance :

- Un point de vue hors de la zone n'est pas accepté (avertissement affiché).
- Si la différence MNS − MNT au point de vue dépasse la hauteur d'œil (arbre, bâti), un
  avertissement « sous la canopée » apparaît (relief « sursol » seulement) : la caméra est alors
  dans la surface affichée. Déplacer le point de vue ou relever la hauteur d'œil.
- Le contrôle Panoramax est désactivé par défaut (panneau « Avancé ») ; il utilise le réseau.

## 3. Ligne de commande

Les quatre sous-commandes, avec leur aide complète (`uv run vueterrain <commande> --help`) :

| Commande | Usage |
|---|---|
| `generate` | `uv run vueterrain generate --bbox xmin,ymin,xmax,ymax --out DIR` : génère le terrain dans DIR. |
| `analyze` | `uv run vueterrain analyze --session FICHIER [--heatmap OBJ_ID] [--out DIR]` : analyse une session. |
| `run` | `uv run vueterrain run --session FICHIER [--heatmap OBJ_ID] [--out DIR]` : génération puis analyse. |
| `session new` | `uv run vueterrain session new --bbox … --out FICHIER` : crée une session (points de vue `--viewpoint`, objets `--object`). |
| `session show` | `uv run vueterrain session show FICHIER` : résume une session (`--json` pour le JSON brut). |

Les codes de retour sont 0 (succès), 1 (erreur inattendue), 2 (arguments ou session invalides),
3 (zone au-delà de la limite de surface), 4 (échec d'acquisition, réseau ou données) et 130
(interruption). La progression va sur stderr, les chemins produits sur stdout.

Exemple complet avec la session fournie dans le dépôt, `examples/session_zone_test.json` (zone de
200 m × 200 m, un point de vue « terrasse », un abri de jardin) :

```bash
uv run vueterrain session show examples/session_zone_test.json
uv run vueterrain run --session examples/session_zone_test.json --heatmap abri
```

Options de vue : `--relief {sol,sursol}` (défaut `sol` : MNT seul, arbres et bâti ignorés ;
`sursol` : MNS), `--view-el-min`, `--view-el-max`, `--view-margin` (degrés, sur `analyze` et `run` ;
`--relief` aussi sur `generate`). Valeurs invalides : code 2.

La première commande ne touche pas au réseau. La seconde télécharge les données au premier
lancement, puis écrit les sorties dans `out/zone_test_run/` (indiqué par la session). Options
détaillées, `--true-north` et exemples de création de session : voir le README, section « Ligne
de commande ».

## 4. Lire le rapport

Le rapport `rapport.html` s'ouvre dans un navigateur. Il est autonome : les images sont intégrées
par défaut. Il reprend les données du dossier d'analyse (voir la liste des sorties dans le README).

### 4.1 Avertissements et sources

Lire d'abord la section **Avertissements** : elle liste les replis, les trous comblés et les
points de vue hors de la grille. La section **Sources, précision et replis** indique pour chaque
couche la source, la résolution, la part de nodata et la licence. Une colonne « Repli » à « oui »
signale une donnée de substitution.

### 4.2 Points de vue et objets

Le tableau donne la position, le sol et l'œil (altitude NGF-IGN69), les secteurs d'intérêt, le
poids du point de vue et la convergence γ. Tous les azimuts du rapport sont en nord du quadrillage
Lambert-93. L'azimut vrai est l'azimut Lambert-93 plus γ.

### 4.3 Métriques par objet

Une ligne par couple objet et point de vue :

| Colonne | Signification |
|---|---|
| Visible | L'objet est visible depuis le point de vue, sans pondération de secteur. |
| Angle solide (sr) | Angle solide des pixels de l'objet effectivement vus. |
| Δaz, Δél (°) | Étendue angulaire de l'objet vu. |
| Paysage masqué (%) | Part du paysage (pixels de plus de 150 m de profondeur, ciel et relief lointain) que l'objet cache, pondérée par les secteurs. |
| Horizon masqué (%) | Part de la ligne d'horizon, dans les secteurs, que l'objet cache. |
| Poids secteur | Poids moyen des pixels de l'objet, entre 0 et 1 (1 dans le secteur). |
| Score (0–100) | Indicateur d'impact visuel : plus il est élevé, plus l'objet gêne. |

Le score combine trois grandeurs saturées : angle solide, paysage masqué et horizon masqué.

```
score = 100 · (0,5 · C_paysage + 0,3 · C_horizon + 0,2 · C_emprise)
C = min(1, grandeur / seuil), seuils : 0,05 sr pour les angles solides, 10° pour l'horizon
```

Les poids et les seuils sont paramétrables (`ImpactParams`). Le score sert à comparer des
positions entre elles : ce n'est pas une mesure physique (ADR 0004).

### 4.4 Vues humaines

Une image par point de vue et par secteur d'intérêt, la plus proche possible de la vision humaine
(ADR 0011) : ce que voit une personne à hauteur d'œil qui tourne la tête d'un bord à l'autre du
secteur (plus 5° de marge de chaque côté).

- **Projection cylindrique équidistante** : 1 pixel = le même angle (≈ 0,045°) en azimut et en
  élévation ; l'horizon est droit et les verticales restent verticales. Champ vertical par défaut
  de −20° à +25°.
- **Avant (sans objet)**, **Après (avec objets)** et **Objets surlignés** : même cadrage. Le
  bandeau du bas porte les azimuts (nord du quadrillage Lambert-93) et les lettres N, NE, E…
- **Rendu** : couleur de l'ortho au sol, ciel en dégradé, voile bleuté croissant avec la distance
  (perspective atmosphérique), ombrage doux.
- **Relief** : par défaut « sol nu » (MNT) : arbres et bâti sont ignorés dans la vue, les
  métriques et la carte de chaleur ; la carte de chaleur n'en propose pas pour autant de position
  sur un toit ou dans un arbre (MNS réel). Le mode « sursol » (MNS) rétablit leur effet de masque.

### 4.5 Horizon lointain

Le tableau par tranches de 30° donne, pour chaque secteur, l'élévation maximale de la crête, son
azimut et sa distance. Le CSV `horizon_<pv>.csv` contient l'horizon complet (un azimut tous les
0,1°). Il est calculé sur le MNT de la scène puis sur les anneaux de relief : il ne contient pas la
végétation ni le bâti de la scène. Les anneaux en MNS (haies, bois, bâti) peuvent former l'horizon
à quelques centaines de mètres ; la colonne « distance de crête » permet de le voir.

### 4.6 Carte de chaleur

La carte de chaleur répond à la question « où placer l'objet ? ». Elle s'applique à l'objet
indiqué par `heatmap_for` (ou choisi dans l'interface).

- **Positions candidates** : un point tous les mètres dans l'emprise de la zone. Sont exclues les
  positions dont l'emprise de l'objet touche du sursol (MNH > 0,5 m), dont la pente dépasse 15 %,
  ou qui sortent du MNT. Le rapport donne le nombre d'exclusions par cause.
- **Position initiale** : le rapport indique son score et si elle est dans le secteur.
- **Score estimé** : calculé sur la grille de positions. **Plus il est bas, moins l'objet gêne.**
- **Top 5** : les cinq meilleures positions, réévaluées par un rendu exact (**score validé**).
  Les ex æquo, à 0,01 point près, sont départagés par la marge d'occlusion (plus elle est grande,
  mieux l'objet est caché), puis par la distance moyenne aux points de vue.
- **Gain / initial** : différence entre le score de la position initiale et le score validé.
- **« Meilleure dans le secteur »** : si aucune des cinq positions n'est dans le secteur d'intérêt,
  la meilleure position située dans le secteur est ajoutée en dernière ligne. C'est la position
  utile quand seul un secteur est acceptable.
- **Score nul** : l'objet est invisible depuis les points de vue, ou entièrement hors des secteurs.
  La colonne « Visible (sans pondération) » distingue les deux cas.
- Si la meilleure position validée n'améliore pas la position initiale, le rapport l'écrit en note.

Les fichiers associés sont `heatmap_<objet>.png` (carte superposée à l'ortho, avec le top 5) et
`heatmap_<objet>.tif` (score par pixel, NaN = exclu, en Lambert-93).

### 4.7 Contrôle Panoramax

Le contrôle compare l'horizon calculé à une photo 360° réelle. Trois cas :

- **« Aucune photo 360° de contrôle (cas normal) »** : aucune photo n'a été fournie ou trouvée.
  C'est fréquent : sur la zone test, aucune photo n'est à moins de 2 km.
- **« Contrôle non concluant »** : la photo est à plus de 1 km du point de vue, ou l'horizon
  calculé n'a pas de relief identifiable au-delà de 2 km (amplitude inférieure à 0,5°). Le verdict
  indique la raison.
- **« Contrôle exploitable »** : comparer visuellement la ligne rouge (horizon calculé depuis la
  position de la photo) aux crêtes de l'image.

La photo est prise au sol, souvent depuis un véhicule, avec une caméra supposée à 2 m. Les haies,
les arbres et le bâti proche cachent souvent le relief. La ligne rouge ne remplace pas une mesure :
elle sert à vérifier que l'horizon est bien placé. Les attributions de la photo (auteur, licence
CC-BY-SA 4.0) figurent sous l'image.

## 5. Ouvrir le terrain dans un logiciel 3D

Le terrain est exporté dans le dossier de sortie. Les fichiers à ouvrir dépendent du logiciel.

| Logiciel | Fichier | État |
|---|---|---|
| Blender | `terrain.glb`, via `import_blender.py` | Script testé (voir ci-dessous). |
| F3D | `terrain.glb` | Ouvert et capturé (`docs/captures/f3d_terrain.png`). |
| MeshLab | `terrain.obj` (+ `terrain.mtl` et `terrain.jpg` dans le même dossier) | Non vérifié dans ce dépôt. |
| QGIS 3D | `mnt.tif` (terrain) et `ortho.tif` (texture) | Non vérifié dans ce dépôt. |

### 5.1 Blender avec `import_blender.py`

Le script est copié dans le dossier de sortie. Il charge le GLB, convertit le repère (Y haut vers Z
haut : X = est, Y = nord, Z = altitude moins l'origine), place une caméra à l'œil de chaque point de
vue et une caméra panoramique équirectangulaire. Il est autonome : il ne dépend pas du projet.

```bash
blender --python import_blender.py -- <dossier_de_sortie>
blender -b --python import_blender.py -- <dossier_de_sortie> --render
```

Options (après `--`) :

| Option | Effet |
|---|---|
| `--render` | Rend, par point de vue, une vue perspective et un panorama 360° (Cycles CPU) dans `renders/`. |
| `--samples N` | Échantillons Cycles (24 par défaut). |
| `--width W` | Largeur du rendu perspective (1280 par défaut). |
| `--pano-width W` | Largeur du panorama (4096 par défaut). |
| `--viewpoint ID` | Ne traite que ce point de vue. |
| `--with-objects` | Importe `scene_objets.glb` (terrain et objets) au lieu de `terrain.glb`. |
| `--save FICHIER` | Enregistre un fichier `.blend`. |
| `--azimuth DEG` | Force l'azimut de visée. Par défaut : milieu du secteur d'intérêt, sinon sud. |

Le script affiche un avertissement si le MNS dépasse le MNT de plus de la hauteur d'œil au point de
vue (arbre ou bâti) : la caméra est alors à l'intérieur de la surface affichée.

### 5.2 F3D

Ouvrir `terrain.glb` dans F3D (application, ou commande `f3d terrain.glb` si elle est installée).
La capture `docs/captures/f3d_terrain.png` montre le rendu obtenu.

### 5.3 MeshLab et QGIS 3D

Ces logiciels n'ont pas été testés avec les fichiers du projet. Pour MeshLab, la voie la plus sûre
est l'OBJ, avec son `.mtl` et son JPEG dans le même dossier. Pour QGIS 3D, charger `mnt.tif` comme
terrain et `ortho.tif` comme image à draper. Le GLB peut s'ouvrir selon la version du logiciel, mais
ce point n'a pas été vérifié.

## 6. FAQ

### Quelle est la taille maximale d'une zone ?

Le côté maximal est de **500 m** par défaut dans l'interface. Il est réglable, mais au-delà le
volume de données LiDAR HD (pixels de 50 cm), le temps de maillage et la mémoire augmentent
fortement. La décimation prend environ 46 s pour 500 m de côté ; au-delà de 400 m, le réglage
`max_error = 1,0` est recommandé (ADR 0008).

### Que se passe-t-il hors couverture LiDAR HD ?

Le client détecte le trou (index WFS vide ou nodata après lecture) et bascule automatiquement sur
**RGE ALTI** pour le MNT. Il n'y a pas de MNS de repli : le MNS est remplacé par le MNT et le rapport
écrit « sursol inconnu ». La végétation et le bâti sont absents, donc l'impact réel peut être
différent. Les replis figurent dans les avertissements et dans la colonne « Repli » du rapport.
La zone de secours du projet, sans LiDAR HD, est à Lille (Lambert-93 : 704200, 7059200, 704400,
7059400).

### Où est le cache, et que contient-il ?

Le cache est dans `data/cache/` à la racine du dépôt, ou dans le dossier indiqué par la variable
d'environnement `VUETERRAIN_CACHE`. Chaque réponse est rangée sous une clé SHA-256 dérivée du
service, de la couche, de l'emprise, de la résolution et du format. Les durées de validité sont les
suivantes : couverture LiDAR HD (index WFS) 7 jours, recherche Panoramax 24 h, photos refusées
30 jours. Supprimer le dossier est sans danger : les données seront téléchargées de nouveau.

### Puis-je travailler hors ligne ?

Pour une analyse déjà faite, oui : un second lancement avec les mêmes paramètres lit le cache
(mesuré à Lille : sorties identiques, aucune requête). Pour une zone, une résolution ou un relief qui n'ont jamais été téléchargés,
le réseau est nécessaire. Sans réseau, l'acquisition échoue avec une erreur de réseau.

### Pourquoi les azimuts ne correspondent-ils pas à ma boussole ?

Les azimuts internes sont au nord du quadrillage Lambert-93. Le nord vrai en diffère de la
convergence γ : −1,34° au point test, environ −5,4° en Bretagne, environ +3,4° en Alsace. L'azimut
vrai est l'azimut Lambert-93 plus γ. Le rapport donne la valeur de γ pour chaque point de vue (ADR 0001).

### Pourquoi le verdict Panoramax est-il « non concluant » ?

Voir la section 4.7. Dans la majorité des cas, la photo est trop éloignée du point de vue ou
l'horizon n'a pas de relief identifiable au-delà de 2 km. Ce verdict ne signifie pas que l'analyse
est fausse.

### Où sont les fichiers produits ?

Dans le dossier de sortie choisi. Le dossier par défaut de l'interface est `out/`, ignoré par git.
Les sorties sont décrites dans le README, section « Sorties produites ».

### Faut-il un compte ou une clé API ?

Non. Les seuls hôtes contactés sont ceux de la liste blanche du client HTTP : Géoplateforme IGN,
le bucket Copernicus DEM sur AWS, Panoramax et les tuiles OpenStreetMap.

### Combien de temps prend une analyse ?

Sur la zone test, l'analyse complète (horizon, panoramas, métriques, heatmap, rapport) prend environ
10 s une fois les données en cache. Le premier téléchargement dure plus longtemps, en fonction du
débit réseau (ADR 0003).
