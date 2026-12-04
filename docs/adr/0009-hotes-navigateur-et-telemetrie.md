# ADR 0009 — Hôtes contactés par le navigateur et télémétrie Streamlit

**Statut** : accepté (phase 5)

## Contexte
La règle « 100 % gratuit, hôtes autorisés uniquement » (CLAUDE.md, SPEC §7.5) vise les appels
réseau du code Python. L'interface Streamlit ajoute deux sources d'appels côté navigateur :
1. `folium` / `streamlit-folium` chargent Leaflet, Leaflet.Draw, Leaflet.awesome-markers,
   Font Awesome, jQuery et Bootstrap depuis des CDN publics (`cdn.jsdelivr.net`,
   `cdnjs.cloudflare.com`, `code.jquery.com`) ; d3 n'est chargé que pour une légende de couleurs
   que l'application n'utilise pas.
2. Streamlit envoie par défaut des statistiques d'usage à `data.streamlit.io`.

## Options
- CDN : (a) les accepter (gratuits, sans clé ni compte, bibliothèques open source) ; (b) embarquer
  les fichiers JS/CSS dans le dépôt et les servir localement (plus de maintenance, versions figées).
- Télémétrie : la laisser (défaut) ou la désactiver.

## Décision
- CDN : option (a). Ils ne servent que des bibliothèques libres, sans clé ni quota facturable ; ils
  sont listés dans la documentation comme hôtes « navigateur ». Le test des hôtes (§7.5) porte sur
  le code Python ; les CDN sont hors de son périmètre mais documentés ici.
- Télémétrie : désactivée par `.streamlit/config.toml` (`browser.gatherUsageStats = false`).
  L'application doit être lancée depuis la racine du dépôt (commande documentée) pour que ce
  fichier soit lu.

## Conséquences
- Hors ligne, la carte ne s'affiche pas (les CDN sont nécessaires) ; la CLI reste utilisable.
- Vérification visuelle de la carte faite en navigateur headless (Playwright) après ouverture des
  trois CDN dans l'environnement cloud de développement.

## Addendum — checkip.amazonaws.com (gate 5)
En mode headless, `streamlit.web.bootstrap._print_url` appelle `net_util.get_external_ip()` pour
afficher une « External URL » : requête vers `checkip.amazonaws.com` (hôte hors liste autorisée).
Décision : `browser.serverAddress = "localhost"` dans `.streamlit/config.toml`. Streamlit n'affiche
alors que `URL: http://localhost:<port>` et ne cherche plus l'IP externe ; le contrôle d'origine
(CORS/WebSocket) teste `localhost` en premier, donc l'accès local n'est pas affecté.
Vérification : lancement headless (`--server.port 8601`) avec `net_util._make_blocking_http_get`
espionné : aucun appel (contre deux appels, HTTP puis HTTPS, sans ce réglage) ; page et
`/_stcore/health` répondent en local. Pour accéder depuis une autre machine, passer
`--browser.serverAddress <hôte>` (l'IP externe n'est alors toujours pas interrogée).
