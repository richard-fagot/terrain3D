# VueTerrain

VueTerrain produit un terrain 3D texturé à partir des données ouvertes de l'IGN (MNT et MNS
LiDAR HD, orthophotographie) et mesure l'impact visuel d'un objet (abri, cabane, poteau,
portique…) depuis un ou plusieurs points de vue. Il calcule une vue humaine du secteur d'intérêt avec et sans
l'objet, les métriques d'emprise et de masquage, une carte de chaleur des emplacements les moins
gênants, et un rapport HTML.

Le projet est 100 % gratuit : aucune clé d'API, aucun compte, aucun service payant. Le code Python
ne contacte que quatre services (IGN, Copernicus, Panoramax, OpenStreetMap), déclarés dans une liste blanche unique
(`vueterrain.acquisition.http`) ; le navigateur, pour l'interface, charge en plus les fonds de carte
et des bibliothèques JavaScript depuis des CDN. Voir la section « Hôtes réseau ».

<p align="center">
  <img src="docs/captures/blender_overview.png" alt="Vue d'ensemble du terrain texturé dans Blender" width="60%">
</p>

| | |
|---|---|
| ![Terrain texturé ouvert dans F3D](docs/captures/f3d_terrain.png) | ![Panorama équirectangulaire 360° rendu dans Blender](docs/captures/blender_panorama.png) |
| Terrain texturé (GLB) ouvert dans F3D | Panorama équirectangulaire 360° rendu dans Blender |

## Fonctionnalités

- **Acquisition automatique** dans une zone rectangulaire (Lambert-93, EPSG:2154) : MNT et MNS
  LiDAR HD à 0,5 m, orthophoto à 20 cm, relief lointain jusqu'à 100 km, avec cache disque.
- **Replis signalés** : RGE ALTI 1 m là où le LiDAR HD manque, Ortho-Express si moins de 90 % des
  pixels de la BD ORTHO sont utiles, Copernicus GLO-30 hors de France ou dans les trous du relief lointain. Chaque repli est
  consigné dans les métadonnées et le rapport.
- **Terrain 3D texturé** : maillage TIN adaptatif (≈ 50 cm près des points de vue, plus grossier
  au loin), texture UV planaire, altimétrie exacte aux nœuds proches (ADR 0008).
- **Exports** : GLB (format prioritaire), OBJ + MTL + JPEG, PLY optionnel, GeoTIFF des MNT, MNS
  et ortho, `metadata.json`, script `import_blender.py`.
- **Horizon lointain** : profil d'horizon sur 3600 azimuts, corrigé de la courbure terrestre et
  de la réfraction (k = 0,13), exporté en CSV et en PNG.
- **Vues humaines** : par secteur d'intérêt, avant, après (avec objets) et différence surlignée.
- **Objets paramétriques** (boîte, cylindre) et maillages glTF/OBJ importés.
- **Métriques d'impact** par objet et point de vue : angle solide, emprise angulaire,
  pourcentage de paysage et de ligne d'horizon masqués, score 0–100 pondéré par secteur (ADR 0004).
- **Carte de chaleur** : positions candidates au pas de 1 m, exclusions (sursol, pente > 15 %),
  top 5 validé par rendu exact, meilleure position dans le secteur d'intérêt.
- **Contrôle Panoramax** optionnel : une photo 360° de la zone, avec la ligne d'horizon calculée
  superposée (verdict « non concluant » si la photo est trop éloignée ou sans relief).
- **Rapport HTML** autonome (images intégrées) avec les métriques, les sources, les limites et les
  attributions.

## Captures

Les captures ci-dessus viennent de la zone test (200 m × 200 m, Haute-Garonne) ; le panorama
est un rendu Blender de test.

## Installation

Trois commandes, depuis un terminal :

```bash
git clone https://github.com/richard-fagot/terrain3D.git && cd terrain3D
uv sync
uv run vueterrain ui
```

`uv sync` installe les dépendances dans `.venv/`. Pour accélérer les calculs avec numba
(extra optionnel) : `uv sync --extra fast`.

`vueterrain ui` fonctionne depuis n'importe quel répertoire : il passe à Streamlit les options
qui désactivent l'envoi de statistiques d'usage et la recherche d'IP externe (ADR 0009). La
commande `streamlit run` directe (variante « depuis la racine du dépôt ») ne lit
`.streamlit/config.toml` que si elle est lancée à la racine. Si `uv`
affiche un avertissement sur `UV_NATIVE_TLS`, faire `unset UV_NATIVE_TLS` (sans conséquence).

## Prérequis

- **Python ≥ 3.11** (géré par `uv`, qui peut installer la version nécessaire).
- **[uv](https://docs.astral.sh/uv/)** pour installer les dépendances et lancer les commandes.
- Une connexion Internet au premier lancement (téléchargement des données IGN, Copernicus,
  Panoramax). Ensuite, le cache permet de rejouer une analyse sans réseau (voir la FAQ du guide).
- **Blender** (optionnel) pour ouvrir la scène avec `import_blender.py` et produire des rendus.
  Ce n'est jamais une dépendance du projet.
- **F3D** (optionnel) pour visualiser le GLB. Idem, hors dépendances.

## Interface web

```bash
uv run vueterrain ui [--port N] [--headless]
# variante, depuis la racine du dépôt uniquement (lit .streamlit/config.toml) :
uv run streamlit run src/vueterrain/app/main.py
```

Streamlit affiche l'adresse d'accès (en général `http://localhost:8501`). La page comporte une
carte à gauche, des panneaux à droite et des réglages dans la barre latérale.

![Carte et panneaux de l'interface, avant le tracé de la zone](docs/captures/ui_carte.png)

![Résultats d'une analyse : panoramas, métriques et téléchargements](docs/captures/ui_resultats.png)

### Obtenir le GLB en 4 clics

1. Choisir l'outil rectangle de la carte (icône carré).
2. Tracer le rectangle de la zone en glissant (la légende indique « 2 clics pour dessiner la
   zone »). La surface et une durée estimée s'affichent sous le panneau.
3. Cliquer sur **Générer le terrain**. Une barre de progression par étape s'affiche : altimétrie,
   ortho, relief intermédiaire, relief lointain, maillage, exports.
4. Cliquer sur **Télécharger GLB**.

Si le rectangle dépasse le **côté max** (500 m par défaut, réglage « Côté max de la zone »), un
message l'indique et le bouton « Générer le terrain » reste désactivé. La zone peut aussi être saisie dans « Saisie
manuelle de la zone » (`xmin,ymin,xmax,ymax`, en EPSG:2154 ou EPSG:4326 longitude, latitude), ou
prendre la zone test (Haute-Garonne) avec le bouton prévu. Le fond de carte (Plan IGN,
Satellite — photo aérienne IGN — ou OpenStreetMap) se change directement sur la carte, avec le
sélecteur en haut à droite, ou dans la barre latérale (fond affiché au départ). La vue satellite
aide à placer points de vue et objets ; le zoom va jusqu'au niveau 22 (≈ 3 cm par pixel, tuiles
agrandies au-delà du 19). Le calque « Grille Lambert-93 » (même sélecteur) trace une grille dont
le pas suit le zoom (0,5 m au zoom maximal) et un encart donne les coordonnées Lambert-93 sous la
souris. En mode Objet, un aperçu transparent de l'objet (dimensions et rotation courantes) suit
la souris : son centre est le point qui sera cliqué. L'objet est posé au point le plus bas du sol
nu (MNT) sous son emprise, règle commune aux vues, au score, à la carte de chaleur et aux
exports (ADR 0008) ; « Centrer la carte » accepte
`latitude, longitude`.

Une génération déjà faite n'est pas recalculée tant que la session n'a pas changé. Si elle a
changé, l'interface le signale : cliquer à nouveau sur « Générer le terrain ».

### Modes de clic

Le réglage « Action au clic sur la carte » détermine ce que fait un clic :

- **Dessiner la zone** (défaut) : tracé du rectangle.
- **Point de vue** : chaque clic dans la zone ajoute un point de vue (`pv1`, `pv2`…) avec la
  hauteur d'œil et le secteur courants. Un clic hors de la zone affiche un avertissement.
- **Objet** : chaque clic pose l'objet choisi, à l'altitude du MNT.

Les panneaux « Saisie par coordonnées Lambert-93 » (point de vue et objet) permettent de placer
un élément par ses coordonnées x, y en mètres.

### Point de vue : hauteur d'œil et secteur

- **Hauteur d'œil** : « Assis (1,10 m) » (défaut), « Debout (1,65 m) » ou « Personnalisée » (0,3 à
  50 m, 1,40 m par défaut).
- **Secteur d'intérêt** (coché par défaut) : curseur des azimuts de 0° à 360°, sens horaire
  (150° à 240° par défaut). Le secteur courant est copié dans chaque point de vue posé.
- **Secteur franchissant le nord** : sans la case, le secteur va de l'azimut min à l'azimut max en
  passant par l'est. Avec la case, il va de l'azimut max à l'azimut min en passant par le nord.
  Pour un secteur de 300° à 60° en passant par le nord, régler le curseur entre 60 et 300 et
  cocher la case.
- **Azimuts en nord vrai** : les azimuts saisis sont convertis du nord géographique vers le nord
  Lambert-93 (convergence γ, indiquée sous le panneau). Sans cette case, les azimuts sont ceux du
  quadrillage Lambert-93 (ADR 0001).

### Objet

Le menu « Type d'objet » propose le catalogue (abri de jardin, cabane, poteau, portique de jeux,
garage, pergola) ou « Import glTF/GLB/OBJ ». Pour un objet du catalogue, les dimensions sont
modifiables (rayon pour un poteau ; largeur et profondeur pour les autres ; hauteur), ainsi que
la couleur et la rotation (curseur de 0° à 359°, sens horaire, nord Lambert-93).

Pour un import, téléverser un fichier `.glb`, `.gltf` ou `.obj` ; « Hauteur cible » le redimensionne
(0 = taille d'origine du fichier).

Le panneau « Éléments posés » liste les points de vue et objets ; chacun se supprime avec ✕, et
« Tout effacer » vide la liste.

### Avancé

Le panneau « Avancé » de la barre latérale règle le maillage et les données :

- **Maillage automatique** (coché) : erreur verticale maximale de 1,0 m au-delà de 400 m de côté,
  0,5 m sinon. Décoché, il faut régler « Erreur verticale max (m) » (0,1 à 5 m, 0,5 m par défaut)
  et « Rayon de détail (m) » (10 à 200 m, 60 m par défaut).
- **Anneau intermédiaire de 2 km** (coché) : relief intermédiaire MNS LiDAR HD, plus lent au
  premier calcul.
- **Contrôle Panoramax** (décoché) : recherche la photo 360° la plus proche (rayon de 10 km) et
  produit le contrôle d'horizon. Cette option utilise le réseau et ne sert qu'à vérifier
  l'horizon calculé (voir le guide, section 4.7).

La limite de surface (« Côté max de la zone », de 50 à 5 000 m, 500 m par défaut) est dans
« Réglages ». Au-delà de 500 m, le temps de calcul et la mémoire augmentent fortement.

### Vue et relief

Le panneau « Vue et relief » de la barre latérale règle l'analyse (ADR 0011) :

- **Relief** : « Sol nu (relief du terrain) » (défaut, MNT : arbres et bâti ignorés pour la vue et
  le score) ou « Avec arbres et bâti (MNS) ». Changer le relief invalide les résultats ; la scène
  est réacquise si l'anneau intermédiaire diffère (MNT ou MNS).
- **Champ vertical** : « Bas » (−60 à −1°, défaut −20°) et « Haut » (1 à 60°, défaut +25°).
- **Marge latérale** autour du secteur : 0 à 30° (défaut 5°).

### Analyse et résultats

Sous « Impact visuel », choisir éventuellement l'objet de la carte de chaleur puis cliquer sur
**Analyser l'impact visuel** (au moins un point de vue et une zone valide sont nécessaires). Le
terrain déjà généré est réutilisé.

Les résultats s'affichent sous « Résultats » :

- **Avertissements** (dépliés) : replis, trous comblés, points de vue hors grille, et
  l'avertissement « sous la canopée » décrit ci-dessous ;
- **vues humaines** (une par secteur d'intérêt, pour le point de vue choisi) : « Avant » puis
  « Après (avec objets) » l'une sous l'autre en pleine largeur, et, repliée, « Différence » ; la
  légende donne le secteur, le champ vertical et le mode de relief (un menu « Point de vue »
  apparaît s'il y en a plusieurs) ;
- **Métriques** : une ligne par objet et point de vue, et le score moyen pondéré ;
- **Carte de chaleur** : meilleure position **dans le secteur d'intérêt** (score validé), puis la
  meilleure position globale avec la mention « hors secteur » si elle n'est pas dans le secteur, et
  image dans un panneau repliable ;
- **Téléchargements** : GLB, OBJ (zip), GeoTIFF (zip), `import_blender.py`, la vue « après » du
  point de vue affiché (PNG), `rapport.html` et `session.json`. « Tout télécharger (zip) » ne contient que les fichiers produits par le dernier
  passage (génération et analyse de la session courante), pas ceux d'analyses antérieures restées
  dans le dossier de sortie partagé.

La carte affiche les résultats : heatmap optionnelle (case « Afficher la heatmap sur la carte »,
réglage d'opacité) et marqueurs 1 à 5 pour les meilleures positions ; la meilleure position du secteur d'intérêt a un
marqueur vert distinct (étoile), sans doublon.

### Avertissement « sous la canopée »

En relief « Avec arbres et bâti » seulement : si la différence MNS − MNT au point de vue dépasse la hauteur d'œil (arbre, haie ou bâti sous le
point de vue), un avertissement le signale : dans la section « Résultats » de l'interface, et sur
stderr avec la CLI. Le panorama est alors partiellement masqué : déplacer le point de vue ou
relever la hauteur d'œil. Le même chiffre est écrit dans `metadata.json` (`dsm_minus_dtm_m`).
Cet avertissement n'est émis qu'en relief « sursol » : en relief « sol » (défaut, ADR 0011),
arbres et bâti sont ignorés et ne peuvent pas masquer la vue.

### Sessions

Une session (`session.json`) contient la zone, les points de vue, les objets et le dossier de
sortie. Elle se gère dans la barre latérale :

- **Enregistrer la session (JSON)** : téléchargement du fichier ;
- **Enregistrer dans le dossier de sortie** : écrit `session.json` dans le dossier de sortie ;
- **Charger une session (chemin)** : chemin d'un fichier lisible par la machine qui exécute
  Streamlit ; ou **téléverser un JSON**.

Le fichier est le même que celui de la ligne de commande (`--session`). Exemple : `examples/session_zone_test.json`.

## Ligne de commande

```bash
uv run vueterrain --help
uv run vueterrain <commande> --help
```

| Commande | Rôle |
|---|---|
| `generate --out DIR` | Télécharge et génère le terrain (GLB, OBJ, GeoTIFF, `metadata.json`, script Blender) et écrit `session.json` dans DIR. Zone via `--bbox` ou `--session`. |
| `ui [--port N] [--headless]` | Lance l'interface Streamlit depuis n'importe quel répertoire, télémétrie désactivée. |
| `analyze --session FICHIER` | Analyse l'impact visuel des objets d'une session (horizon, panoramas, métriques, heatmap, rapport). |
| `run --session FICHIER` | Enchaîne `generate` et `analyze` (la scène reste en mémoire entre les deux). |
| `session new --out FICHIER` | Crée un fichier de session à partir des options de zone, de points de vue et d'objets. |
| `session show FICHIER` | Résume une session (`--json` pour le JSON brut). |

Options d'acquisition (`generate`, `analyze`, `run`) :

- `--max-side-m M` : côté maximal de la zone (défaut 500 m). Au-delà, la commande s'arrête avec le
  code 3. `session new` (aussi `--max-side-m`) refuse une zone trop grande ; `session show` signale
  le dépassement sans échouer.
- `--far-radius-m M` (défaut 100 000 m) et `--far-resolution-m M` : portée et pas du relief lointain.
- `--no-ortho` : ne pas télécharger l'orthophoto.

Options de zone, de points de vue et d'objets (`generate`, `session new`) :

- `--bbox xmin,ymin,xmax,ymax` : zone en Lambert-93 (EPSG:2154) par défaut.
- `--crs {EPSG:2154,EPSG:4326}` : CRS de `--bbox`, `--viewpoint` et `--object`. Avec EPSG:4326,
  écrire longitude, latitude. Le rectangle est alors l'enveloppe des quatre coins.
- `--viewpoint x,y[,œil[,az0-az1]]` (répétable) : point de vue ; hauteur d'œil en mètres (défaut
  1,10), ou `assis` (1,10) ou `debout` (1,65) ; secteur d'intérêt `az0-az1` en degrés, sens horaire.
  Le secteur va de az0 à az1 (passe par le nord si az0 > az1, par exemple `300-60`).
- `--true-north` : les azimuts des secteurs sont saisis en nord vrai et convertis en nord
  Lambert-93 au point de vue (azimut vrai = azimut L93 + convergence, ≈ −1,3° dans le Sud-Ouest).
  Cette option ne concerne ni `--bbox` ni la rotation `rot` de `--object`.
- `--object type:x,y[,rot]` (répétable) : objet du catalogue, `type` parmi `abri_jardin`, `cabane`,
  `poteau`, `portique_jeux`, `garage`, `pergola` ; `rot` = rotation horaire en degrés (défaut 0).

Options propres à `analyze` et `run` :

- `--session FICHIER` (obligatoire) : session JSON. Elle doit contenir une zone et au moins un point de vue.
- `--out DIR` : dossier de sortie (défaut : `output_dir` de la session, `out` si absent).
- `--heatmap OBJ_ID` : carte de chaleur pour cet objet (identifiant de la session, par exemple `abri`).
- `--panoramax` : contrôle par photo 360° Panoramax (réseau).

Relief et vue humaine (`--relief` aussi sur `generate`, car il change l'anneau intermédiaire) :

- `--relief {sol,sursol}` (défaut `sol`) : sol = relief du sol seul (MNT), arbres et bâti ignorés
  pour la vue et le score ; sursol = MNS.
- `--view-el-min DEG` (défaut −20), `--view-el-max DEG` (défaut 25) : champ vertical de la vue
  (min < 0 < max, ±60°). `--view-margin DEG` (défaut 5) : marge autour du secteur.
- Valeurs invalides : code de retour 2. Ces réglages ne sont pas enregistrés dans la session JSON
  (le modèle `Session` ne les porte pas) ; les repasser à chaque commande.

Options propres à `session new` : `--out FICHIER` (obligatoire), `--output-dir DIR` (dossier de
sortie consigné dans la session). `session show` accepte `--json`.

### Exemples

Créer une session, sans réseau (un abri de jardin à 0,5 m près du point de vue) :

```bash
uv run vueterrain session new \
  --bbox 550000,6237700,550200,6237900 \
  --viewpoint 550100,6237800,1.1,150-240 \
  --object abri_jardin:550092.2,6237771,195 \
  --output-dir out/ma_zone \
  --out out/ma_zone/session.json
```

Autre saisie, en coordonnées géographiques et en nord vrai (les points sont convertis en
Lambert-93 ; le rectangle est l'enveloppe des quatre coins) :

```bash
uv run vueterrain session new --crs EPSG:4326 \
  --bbox 1.154818,43.222731,1.157220,43.224572 \
  --viewpoint 1.156019,43.223652,assis,150-240 --true-north \
  --out out/ma_zone_wgs84/session.json
```

Résumer la session :

```bash
uv run vueterrain session show out/ma_zone/session.json
```

Générer le terrain directement, sans session (les données sont téléchargées au premier lancement) :

```bash
uv run vueterrain generate \
  --bbox 550000,6237700,550200,6237900 \
  --viewpoint 550100,6237800,1.1,150-240 \
  --object abri_jardin:550092.2,6237771,195 \
  --out out/ma_zone
```

Analyser une session déjà prête, avec une carte de chaleur pour l'objet `abri_jardin` :

```bash
uv run vueterrain analyze --session out/ma_zone/session.json --heatmap abri_jardin --out out/ma_zone
```

Exemple complet avec la session de la zone test, fournie dans le dépôt
(`examples/session_zone_test.json` : zone 200 × 200 m, un point de vue « terrasse » à 1,10 m avec
le secteur 150°–240°, un abri de jardin `abri`, dossier de sortie `out/zone_test_run`) :

```bash
uv run vueterrain session show examples/session_zone_test.json
uv run vueterrain run --session examples/session_zone_test.json --heatmap abri
```

`session show` répond, hors réseau :

```
Session examples/session_zone_test.json : 200 × 200 m ; 1 point(s) de vue ; 1 objet(s)
  zone : 550000.0,6237700.0,550200.0,6237900.0 (EPSG:2154)
  point de vue terrasse : (550100.0, 6237800.0) œil 1.1 m ; 150–240° (L93)
  objet abri : box 3×2×2.3 m en (550092.2, 6237771.0), rotation 195°
  dossier de sortie : out/zone_test_run
```

`run` écrit ensuite dans `out/zone_test_run/` les fichiers listés dans « Sorties produites »,
et affiche sur stdout les chemins produits et les métriques, avec la progression sur stderr. Le
premier lancement télécharge les données (LiDAR HD, ortho, relief lointain) ; les suivants
utilisent le cache.

### Codes de retour

| Code | Signification |
|---|---|
| 0 | Succès. |
| 1 | Erreur d'exécution inattendue. |
| 2 | Arguments invalides, fichier de session introuvable ou invalide, objet de carte de chaleur inconnu, analyse sans point de vue. |
| 3 | Zone au-delà de la limite de surface (`--max-side-m`). |
| 4 | Échec d'acquisition (réseau, données absentes). |
| 130 | Interruption (Ctrl+C). |

Les messages d'erreur sortent sur stderr, préfixés par `vueterrain:`.

## Sorties produites

Le dossier d'export (`export_all`) contient :

| Fichier | Contenu |
|---|---|
| `terrain.glb` | Terrain texturé au format glTF (Y haut). Les métadonnées VueTerrain (origine L93, attributions) sont dans `scenes[0].extras`. |
| `scene_objets.glb` | Terrain et objets dans un même GLB (seulement si des objets sont fournis). |
| `terrain.obj`, `terrain.mtl`, `terrain.jpg` | Même maillage en OBJ (Z haut), matériau et texture JPEG q = 90. |
| `terrain.ply` | Maillage PLY ASCII (seulement avec `with_ply=True`). |
| `mnt.tif` | MNT sol nu, GeoTIFF float32 EPSG:2154, altitudes NGF-IGN69. |
| `mns.tif` | MNS (surface, sursol inclus), même format. |
| `ortho.tif` | Orthophoto RGB, avec canal alpha si des pixels sont vides. |
| `metadata.json` | Repère (origine L93), attributions (les 4 mentions obligatoires puis le détail des sources utilisées ; idem dans les extras du GLB et la balise `ATTRIBUTION` des GeoTIFF), licences, provenance des couches, statistiques du maillage, points de vue, objets, fichiers produits. |
| `import_blender.py` | Script autonome d'import dans Blender (`blender --python import_blender.py -- <dossier>`). |

Sans point de vue, le maillage utilise le **centre de la bbox** comme zone pleine résolution
(`near_radius`) ; `metadata.json` l'indique dans `mesh.full_resolution_points` et
`mesh.full_resolution_xy`.

Le dossier d'analyse (`run_analysis`) contient :

| Fichier | Contenu |
|---|---|
| `horizon_<pv>.csv` | Horizon par azimut : azimut, élévation (°), distance de crête (m). L'en-tête donne la cascade de MNT, la convergence γ et les attributions. |
| `horizon_<pv>.png` | Profil d'horizon, attributions en pied d'image. |
| `vue_<pv>_avant.png` | Vue humaine du secteur, sans objet : ce que voit une personne à hauteur d'œil en tournant la tête d'un bord à l'autre du secteur (± 5°), de −20° à +25° (ADR 0011). Second secteur : suffixe `_s2`. Sans secteur : 90° centrés sur le premier objet visible, sinon plein sud. |
| `vue_<pv>_apres.png` | Même cadrage, avec les objets. |
| `vue_<pv>_diff.png` | Même cadrage, objets surlignés (seulement s'il y a des objets). |
| `panorama_buffers.npz` | Buffers 360° profondeur et ID avant/après (base des métriques), azimuts et élévations. |
| `heatmap_<objet>.tif` | Score d'impact par position, GeoTIFF EPSG:2154 (NaN = position exclue). |
| `heatmap_<objet>.png` | Carte de chaleur superposée à l'ortho, top 5 et meilleure position dans le secteur. |
| `panoramax_controle.jpg` | Photo 360° Panoramax avec la ligne d'horizon calculée (seulement si une photo est fournie). |
| `rapport.html` | Rapport autonome : relief utilisé, points de vue, métriques, vues humaines, heatmap, contrôle Panoramax, limites, sources et attributions. |

Avec plusieurs points de vue, les panoramas, les buffers et le contrôle Panoramax portent le
suffixe `_<pv>`. Le script `import_blender.py --render` écrit en plus `renders/` (vue d'ensemble,
vue perspective et panorama par point de vue).

## Utilisation en Python

L'enchaînement `acquire` → `export_all` → `run_analysis` est celui du test réseau
`tests/test_analysis_network.py`. Les signatures ci-dessous sont celles du code.

```python
from vueterrain.acquisition import acquire
from vueterrain.analysis import make_sector, run_analysis
from vueterrain.domain import Bbox, ObjectShape, SceneObject, Viewpoint
from vueterrain.export import export_all

bbox = Bbox(550_000, 6_237_700, 550_200, 6_237_900)  # Lambert-93, 200 m × 200 m
pv_xy = (550_100.0, 6_237_800.0)

# 1. Acquisition : MNT, MNS, ortho, relief lointain (cache disque)
acq = acquire(bbox, [pv_xy])
scene = acq.scene

# 2. Point de vue (œil à 1,10 m, secteur 150°–240°) et objet
vp = Viewpoint("terrasse", *pv_xy, eye_height=1.10, sectors=(make_sector(150, 240),))
abri = SceneObject(
    "abri", ObjectShape.BOX, 550_120.0, 6_237_770.0,
    height=2.3, width=3.0, depth=2.0, rotation_deg=195.0, name="Abri",
)  # fmt: skip

# 3. Export : terrain.glb, terrain.obj, GeoTIFF, metadata.json, import_blender.py
export_all(scene, "out/zone_test", viewpoints=[vp], objects=[abri])

# 4. Analyse : horizon, panoramas, métriques, heatmap, rapport.html
res = run_analysis(scene, [vp], [abri], "out/zone_test_analyse", heatmap_for="abri")
print(res.metrics_for("abri")[0].score, res.heatmap_initial_score)
```

Signatures utiles :

- `acquire(bbox, viewpoints_xy=(), far_radius_m=100_000.0, progress=None, *, resolution, far_resolution, with_ortho, with_panoramax, mid_radius_m, …) -> AcquisitionResult` ; `acq.scene` est une `TerrainScene`, `acq.warnings` liste les replis et trous.
- `export_all(scene, out_dir, viewpoints=(), objects=(), progress=None, *, near_radius=60.0, max_error=0.5, decimate=True, with_ply=False) -> dict[str, Path]`.
- `run_analysis(scene, viewpoints, objects, out_dir, params=ImpactParams(), heatmap_for=None, panoramax=None, progress=None, *, far_dems=None, …) -> AnalysisResult`. `heatmap_for` accepte l'identifiant d'un objet de `objects`.
- `make_sector(az_start, az_end, params=None, label="")` : secteur d'intérêt en nord Lambert-93.

Les azimuts de l'API sont en nord du quadrillage Lambert-93, comme dans les fichiers produits
(voir « Données et précision »).

## Données et précision

### Sources

| Besoin | Source principale | Résolution | Repli |
|---|---|---|---|
| MNT sol nu, zone proche | IGN LiDAR HD, MNT (WMS-R Géoplateforme) | 0,5 m | RGE ALTI, sur les trous uniquement |
| MNS sursol, zone proche | IGN LiDAR HD, MNS | 0,5 m | aucun : sursol inconnu (signalé) |
| Orthophoto | BD ORTHO (`ORTHOIMAGERY.ORTHOPHOTOS`) | 20 cm | Ortho-Express 2025 |
| Anneau intermédiaire (≈ 2 km) | MNS LiDAR HD réduit à 5 m par maximum de blocs 5 × 5 | 5 m | RGE ALTI 5 m (sol nu) |
| Relief lointain (100 km) | RGE ALTI, demandé à 25 m jusqu'à 50 km puis à 50 m (sources natives de 1, 5 ou 25 m selon la zone) | 25–50 m | Copernicus GLO-30 (MNS), hors France et trous |
| Fond de carte (interface) | Plan IGN (WMTS) | — | OpenStreetMap |
| Photo 360° de contrôle | Panoramax (optionnel) | — | aucune photo : cas normal |

Les noms de couches ne sont jamais codés en dur : ils sont lus dans `data/sources.json`, produit
par `scripts/scout_sources.py` (découverte rejouable par GetCapabilities). Les décisions sont
consignées dans `docs/adr/0002-sources-donnees.md`.

### Nord : quadrillage Lambert-93 et nord vrai

Tous les azimuts internes (panoramas, horizons, CSV, secteurs, rotations d'objets) sont comptés
depuis le **nord du quadrillage Lambert-93**, c'est-à-dire l'axe +Y d'EPSG:2154. Le nord
géographique diffère de la **convergence des méridiens** γ :

- azimut vrai = azimut Lambert-93 + γ ;
- γ ≈ −1,34° au point test, environ −5,4° à la pointe bretonne, environ +3,4° en Alsace ;
- γ est indiqué dans le CSV d'horizon, les images et le rapport.

Les fonctions `grid_to_true_azimuth` et `true_to_grid_azimuth` (module `vueterrain.viewshed`,
exportées par `vueterrain.analysis`) convertissent dans les deux sens. Voir ADR 0001.

### Précision mesurée sur la zone test

- Altimétrie exportée égale aux dalles sources aux nœuds (GeoTIFF : écart nul sur 2 000 points).
- Maillage : erreur verticale maximale de 0,498 m loin des points de vue, nulle dans un rayon de
  60 m, RMS de 4,5 cm (ADR 0008).
- LiDAR HD contre RGE ALTI sur 20 points : biais +0,27 m, RMSE 0,41 m (ADR 0002). Sur une autre
  bande de test, le raccord LiDAR HD / RGE ALTI limite le saut résiduel à 0,18 m (ADR 0005).
- Horizon contrôlé indépendamment à ±0,07° sur quatre sommets pyrénéens (journal du plan).
- Panorama : 0,1° par pixel, de −20° à +30° en élévation (3600 × 500 pixels).

### Temps de calcul indicatifs

Mesurés sur le conteneur de développement (ADR 0003 et ADR 0008) : analyse complète de la zone
test en 9 à 11 s hors téléchargements ; maillage d'une zone de 500 m × 500 m en environ 46 s
(26 s avec `near_radius = 40` m et `max_error = 1,0`).

## Limites connues

- **Rendu 2,5D** : le terrain est un champ de hauteur. Les surplombs (dessous d'arbres, auvents,
  ponts, porches) ne sont pas modélisés.
- **Œil sur le MNT, maillage sur le MNS** : sous un arbre ou un toit, la caméra peut se trouver
  dans la surface affichée. `metadata.json` donne `dsm_minus_dtm_m` par point de vue, et
  `import_blender.py` avertit.
- **Relief lointain en sol nu** : les anneaux en MNT (RGE ALTI) n'ont ni végétation ni bâti. La
  ligne d'horizon est alors sous-estimée et l'impact réel peut être plus faible. Le rapport le signale.
- **Copernicus GLO-30** (repli lointain) est un MNS à 30 m, altitudes EGM2008 (écart inférieur
  à 1 m environ à NGF-IGN69). Sa résolution est grossière.
- **Pas d'anticrénelage** : les arêtes d'objets sont exactes au centre de pixel près.
- **Objets** : en panorama et en heatmap, un maillage importé et un cylindre sont traités par
  leur boîte englobante (ADR 0003 et ADR 0004).
- **Score** : c'est un indicateur construit (pondérations et saturations paramétrables, ADR 0004),
  à comparer entre positions, pas une mesure physique.
- **Panoramax** : les photos sont prises au sol et peu nombreuses. Sur la zone test, aucune photo
  n'est à moins de 2 km, et la première est à environ 5,25 km (ADR 0002). Le contrôle ne détecte
  pas automatiquement la ligne de ciel de la photo : le verdict « non concluant » est fréquent.
- **Hors de France** : le projet vise la France métropolitaine. Hors couverture LiDAR HD et
  RGE ALTI, seul le relief lointain bascule sur Copernicus. Sentinel-2, prévu par la spécification,
  n'est pas implémenté.
- **Littoral** : en topo-bathymétrie (RGE ALTI à 25 m, golfe du Morbihan), des creux côtiers de
  quelques mètres sous 0 peuvent apparaître dans le relief lointain (ADR 0002).
- **Surface** : la limite de l'interface est de 500 m × 500 m par défaut (réglable). Au-delà de
  400 m de côté, `max_error = 1,0` est recommandé pour garder le temps de maillage raisonnable.

## Hôtes réseau

Liste complète, sources et licences : [`docs/ATTRIBUTIONS.md`](docs/ATTRIBUTIONS.md), section 5.

**Code Python** (`vueterrain.acquisition.http`, `ALLOWED_HOSTS`, seul endroit où des hôtes sont
déclarés) :

| Hôte | Usage |
|---|---|
| `data.geopf.fr` | Géoplateforme IGN : WMS-R (LiDAR HD, RGE ALTI), WFS (index de couverture), WMTS (ortho), GetCapabilities |
| `copernicus-dem-30m.s3.amazonaws.com`, `copernicus-dem-30m.s3.eu-central-1.amazonaws.com` | Copernicus DEM GLO-30 sur AWS (relief lointain hors France, repli) |
| `api.panoramax.xyz`, `panoramax.ign.fr` | API Panoramax (recherche de la photo 360° la plus proche, optionnel) |
| `panoramax.openstreetmap.fr` | Fichiers images des photos Panoramax (optionnel) |

`tile.openstreetmap.org` figure dans la liste blanche, mais le code Python ne l'appelle pas : les
tuiles OpenStreetMap ne sont chargées que par le navigateur (voir ci-dessous). Les URL des
services sont lues dans `data/sources.json` ; `scripts/scout_sources.py` n'appelle que ces hôtes.

**Navigateur** (interface Streamlit uniquement, ADR 0009) :

- fonds de carte : `data.geopf.fr` (Plan IGN et Orthophoto IGN, tuiles WMTS) et
  `tile.openstreetmap.org` (OpenStreetMap) ;
- bibliothèques de la carte, chargées depuis des CDN publics : `cdn.jsdelivr.net` (Leaflet 1.9.4,
  Bootstrap 5.2.2, Font Awesome 6.2.0, feuille de style folium), `cdnjs.cloudflare.com`
  (Leaflet.awesome-markers 2.0.2, Leaflet.draw 1.0.2), `code.jquery.com` (jQuery 3.7.1).

Hors ligne, la carte de l'interface ne s'affiche pas ; la CLI reste utilisable avec le cache.

**Télémétrie Streamlit** : désactivée par `.streamlit/config.toml` (`browser.gatherUsageStats =
false`), donc aucun envoi vers `data.streamlit.io`. Ce réglage n'est lu que si l'application est
lancée depuis la racine du dépôt.

## Développement

### Commandes

```bash
uv run pytest                       # tests (les tests réseau sont exclus)
uv run pytest -m network            # tests réseau réels : data.geopf.fr, Copernicus, Panoramax
uv run pytest -m network tests/test_analysis_network.py -s   # analyse complète de la zone test
uv run ruff check . && uv run ruff format --check .
uv run mypy                         # configuration dans pyproject.toml
uv run vueterrain --help            # CLI
```

Les tests réseau écrivent dans `out/` (ignoré par git). Si `uv` affiche un avertissement sur
`UV_NATIVE_TLS`, faire `unset UV_NATIVE_TLS` : il est sans conséquence.

### Structure

```
src/vueterrain/
  domain/       modèles purs (Bbox, Viewpoint, SceneObject, Raster, PanoramaBuffers…), sans I/O
  acquisition/  clients Géoplateforme, Copernicus, Panoramax, cache disque, client HTTP
  terrain/      fusion MNT/MNS, maillage adaptatif, texture UV, requêtes d'altitude
  horizon/      horizon lointain (courbure et réfraction), CSV et PNG
  viewshed/     rendu panoramique, métriques, score, heatmap, nord L93
  objects/      catalogue paramétrique et import glTF/OBJ, pose sur le MNT
  export/       GLB, OBJ + MTL + JPEG, PLY, GeoTIFF, metadata.json, script Blender
  analysis/     orchestration run_analysis, images, GeoTIFF, Panoramax, rapport HTML
  app/          interface Streamlit
  cli.py        ligne de commande
  pipeline.py   assemblage de haut niveau de l'interface et de la CLI
tests/          pytest : synthétique d'abord, zone réelle en test réseau
scripts/        découverte des sources, captures F3D, vérification des visionneuses
docs/           SPEC.md, PLAN.md, GUIDE.md, ATTRIBUTIONS.md, adr/, captures/
data/           sources.json (découverte), samples/ (échantillons), cache/ (ignoré)
```

Les scripts du dossier `scripts/` :

- `scout_sources.py` : découverte des couches (GetCapabilities, WFS) et mise à jour de `data/sources.json`.
- `f3d_capture.py` : capture PNG d'un GLB avec F3D (bibliothèque `f3d`).
- `check_glb_viewers.sh` : vérifie l'ouverture du GLB dans F3D et dans Blender (`bpy`), sous Xvfb.
- `bpy_run_import.py` : lance `import_blender.py` via `runpy`, à exécuter avec Blender.
- `shrink_captures.py` : réduit les captures PNG pour le dépôt.

### Décisions d'architecture (ADR)

- [0001](docs/adr/0001-conventions-geometriques.md) : conventions géométriques et interfaces du domaine.
- [0002](docs/adr/0002-sources-donnees.md) : sources de données, nodata, grille native, replis.
- [0003](docs/adr/0003-moteur-rendu-panoramique.md) : moteur de rendu panoramique et d'horizon (lancer de rayons numpy).
- [0004](docs/adr/0004-score-impact.md) : métriques et score d'impact visuel.
- [0005](docs/adr/0005-acquisition-grille-et-replis.md) : module d'acquisition, grille de sortie, replis, client HTTP.
- [0006](docs/adr/0006-portee-relief-lointain.md) : portée et résolution du relief lointain.
- [0007](docs/adr/0007-maillage-adaptatif-et-exports.md) : maillage adaptatif et exports.
- [0008](docs/adr/0008-controle-maillage-et-acceptation.md) : contrôle exact du maillage et critère de précision.
- [0009](docs/adr/0009-hotes-navigateur-et-telemetrie.md) : hôtes côté navigateur, télémétrie Streamlit
  désactivée et sous-commande `vueterrain ui`.
- [0010](docs/adr/0010-cache-de-scene.md) : cache de scène.

### Agents

Le projet a été construit avec des sous-agents décrits dans `.claude/agents/` : `geodata-scout`
(sources), `acquisition-dev`, `terrain-dev`, `viewshed-architect` (rendu et métriques), `ui-dev`,
`test-runner`, `reviewer` et `docs-writer`. Le suivi d'avancement est dans `docs/PLAN.md`.

## Licences et attributions

- **Code** : licence MIT (fichier [`LICENSE`](LICENSE), déclarée aussi dans `pyproject.toml`).
- **Données** : elles restent sous les licences de leurs producteurs. Les attributions
  obligatoires, affichées dans l'interface et écrites dans les métadonnées d'export, sont :
  - © IGN – Licence Ouverte Etalab 2.0 (LiDAR HD, RGE ALTI, BD ORTHO, Plan IGN) ;
  - © contributeurs OpenStreetMap (fond de carte, ODbL) ;
  - Panoramax – CC-BY-SA 4.0 (photos 360° ; les images dérivées restent sous CC-BY-SA 4.0) ;
  - Copernicus DEM © DLR/Airbus, texte complet dans `docs/ATTRIBUTIONS.md`.
- Sources, licences exactes, liens et lieux d'affichage : [`docs/ATTRIBUTIONS.md`](docs/ATTRIBUTIONS.md).

## Documentation

- [`docs/GUIDE.md`](docs/GUIDE.md) : parcours utilisateur pas à pas, lecture du rapport, ouverture
  du GLB, FAQ.
- [`docs/SPEC.md`](docs/SPEC.md) : spécification fonctionnelle et technique.
- [`docs/PLAN.md`](docs/PLAN.md) : plan de phases et journal.
- [`docs/adr/`](docs/adr/) : décisions d'architecture.
