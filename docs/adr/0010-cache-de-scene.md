# ADR 0010 — Cache de scène sans pickle

**Statut** : accepté (corrections gate 5)

## Contexte
`generate_terrain` / `analyze` mémorisent la `TerrainScene` dans le dossier de sortie pour relancer
l'analyse sans réacquisition. La première version utilisait `pickle`, or le dossier de sortie peut
provenir d'un dossier partagé (`session.output_dir`) : `pickle.load` y exécuterait du code
arbitraire.

## Décision
- Format : un seul fichier `scene_cache.npz` dans le dossier de sortie, écrit atomiquement
  (fichier temporaire puis renommage), relu par `np.load(..., allow_pickle=False)`.
- Contenu : les tableaux (`dtm`, `dsm`, `far_dem`, `ortho`, `mid_0..n`) conservent leur dtype ;
  un tableau `meta` (octets UTF-8) contient le JSON des métadonnées : version, clé, bbox, repère
  local, transformations, CRS, provenances, avertissements.
- Clé (`pipeline.scene_key`) : version du cache, bbox L93, points de vue hors zone, et toutes les
  options qui changent la scène (rayon et résolution du relief lointain, anneau intermédiaire :
  rayon, résolution, surface ; résolutions MNT et ortho ; `with_ortho`). Les options de maillage
  n'en font pas partie (elles n'influencent que les exports). Toute incohérence (version, clé,
  fichier illisible ou contenant des objets) retourne « pas de cache » : on réacquiert.
- Pas de pickle : ni lecture ni écriture ; un éventuel `scene_cache.pkl` ancien est ignoré.

## Conséquences
- Fichier un peu plus gros que le pickle compressé (`np.savez` non compressé), acceptable.
- Toute évolution de `TerrainScene` impose d'incrémenter `CACHE_VERSION`.
