# TelEtCommande

TelEtCommande est une interface web ergonomique conçue pour contrôler à distance un PC (clavier, souris, multimédia) depuis un smartphone ou un autre appareil.

Le réseau Tailscale ne sert plus qu'aux **présentations** : le Pi, qui y est en
permanence et reste joignable publiquement, met les deux appareils en relation.
Les commandes, elles, passent ensuite en direct — par le wifi local quand le
téléphone et le PC y sont tous deux, ce qui est le cas courant et le plus rapide.
Le téléphone n'a donc **pas besoin d'être sur le tailnet**.

Ce projet est un projet uniquement web codé par Gemini.

---

## Configuration et Installation

### 1. Sur la machine cible (PC à contrôler)

Installez les dépendances Python requises :

```bash
pip install pyautogui flask waitress websockets aiortc aiohttp
```
Lancez ensuite le serveur d'écoute sur la machine cible :
```bash
python3 main.py
```
Le serveur s'exécutera sur le port 5000 (HTTP) et 5001 (WebSocket). Ces deux voies
n'acceptent que les commandes venues du tailnet, et le navigateur les refuse de
toute façon depuis une page en HTTPS : elles ne servent plus que de repli pour la
version en clair. La voie normale est le canal direct ci-dessous.

Le canal WebSocket garde une seule connexion ouverte en permanence : plus de requête HTTP par mouvement de joystick, latence réduite et coupures détectées en quelques secondes. Si le module `websockets` n'est pas installé, la télécommande retombe automatiquement sur le HTTP.

`aiortc` et `aiohttp` servent au **canal direct** (WebRTC), décrit plus bas. Sans eux,
l'agent fonctionne encore, par son WebSocket puis par son repli HTTP.

## Utilisation de la Télécommande Web
1. Ouvrez la page web TelEtCommande.html dans un navigateur sur votre smartphone ou votre tablette.

2. Sélectionnez le preset (1 à 4), modifiez son nom si besoin, et renseignez l'adresse IP de la machine cible.

   Pour le canal direct, ouvrez le menu ☰, appuyez sur **Jumeler ce PC** et recopiez
   le jeton affiché dans le `config.json` créé à côté de `main.py` :

   ```json
   {
       "pi": "https://peakberrypi.tail06e17b.ts.net",
       "jeton": "…"
   }
   ```

   Le jeton ne vaut que pour un utilisateur et pour ce preset. En créer un nouveau
   révoque le précédent, ce qui suffit à déjumeler une machine. Il n'est pas versionné
   (`config.json` est dans `.gitignore`), et l'adresse IP devient alors facultative :
   le téléphone rejoint l'agent par l'intermédiaire du Pi.

3. Interagissez avec les boutons de l'interface pour contrôler votre PC à distance.

## Interface et Fonctionnalités

* L'interface de la télécommande est organisée de manière ergonomique :

* Gros bouton circulaire : Clic principal de la souris.

* Joystick tactile : Déplacement analogique de la souris.

* Contrôles du volume et mode silencieux.

* Raccourcis web dynamiques (YouTube, Google, etc.).

* Raccourcis de navigation et système (Plein écran avec la touche F, défilement haut/bas, entrée, fermeture d'onglet, mise en veille).

* Joystick tactile : Déplacement analogique ultra-fluide et réactif de la souris (avec accumulateur anti-perte de paquets).

## Endpoints API

## Endpoints API

Le serveur Flask écoute sur les requêtes et endpoints suivants :

* **`/press/<action_type>`** (GET, POST) : Exécute une touche ou une action clavier/système (ex: `fullscreen`, `space`, `volumeup`, `click`, etc.).
* **`/move`** (POST) : Déplace le curseur de la souris de manière relative (`dx`, `dy`).
* **`/type`** (POST) : Simule la saisie d'une chaîne de caractères (`text`).
* **`/open-url`** (POST) : Ouvre une URL spécifique dans le navigateur de la machine distante (`url`).
* **`/ping`** (GET) : Test de joignabilité (réponse 204 vide).
* **WebSocket `ws://<IP>:5001`** : messages JSON `ping`, `move`, `press`, `type`, `url` (voir `main.py`).

Les corps JSON sont acceptés en `text/plain` : le navigateur n'envoie alors aucune requête CORS préalable (OPTIONS), ce qui divise par deux les allers-retours.

Exemple de structure d'appel :
```Plaintext
http://<IP_TAILSCALE>:5000/press/fullscreen
```
---

## Le canal direct (WebRTC)

Le téléphone et le PC sont tous deux sur le tailnet, mais c'est le téléphone qui
dort, change de réseau et revient. Lui faire rétablir seul un chemin à froid, c'est
lui faire payer la reconnexion sur son premier appui de bouton.

Le Pi, qui ne dort jamais, sert donc de bureau des présentations : chacun y dépose
son offre, sa réponse et ses candidats ICE (`telecommande/php/agent.php` côté agent,
`api.php` côté page, dans le dépôt du site), puis les deux se parlent en direct,
sans plus passer par lui. Aucun serveur STUN n'est nécessaire — les deux machines
ont une adresse du tailnet, les candidats « host » suffisent, et rien ne part vers
un service tiers.

Deux canaux de données, parce qu'ils n'ont pas les mêmes besoins :

* **`commandes`** — ordonné, fiable, avec accusé de réception. Une touche ne se perd pas.
* **`pointeur`** — ni ordonné ni retransmis (`maxRetransmits: 0`). Un déplacement de
  joystick périmé est abandonné plutôt que renvoyé, et surtout ne bloque pas les
  suivants : c'est le défaut de TCP, et il se voyait jusque sur le WebSocket, où un
  paquet perdu faisait saccader le curseur puis rattraper d'un coup.

L'agent attend en permanence auprès du Pi, qu'un téléphone soit là ou non. Quand
celui-ci revient après vingt minutes, l'agent est déjà en ligne : il n'y a plus
qu'une offre à déposer et une réponse à relever.

### Convention des messages

`t` est le **type** du message (`press`, `move`, `type`, `url`, `ping`), `ts` son
**horodatage** en millisecondes et `seq` son **numéro d'ordre** dans la session.

L'agent refuse ce qui a plus de cinq secondes, mais il ne compare jamais les deux
horloges murales : il mesure un écart (`horloge.py`). Le plus petit décalage observé
sur la session fait référence — c'est celui du message qui a le moins traîné — et
tout âge se compte par rapport à lui. Un téléphone dont la montre dérive de deux
heures reste donc parfaitement utilisable, là où la comparaison directe refusait
**toutes** ses commandes en silence, la page annonçant une machine injoignable
alors que la liaison tenait.

`seq` rend un renvoi sans danger : l'agent ignore un numéro déjà exécuté, donc une
commande rejouée après une coupure ne met jamais deux fois « pause ». L'accusé de
réception signifie « reçue et mise en file », non « exécutée » — la file s'applique
dans la milliseconde, mais la nuance est réelle.

### Ordre des actions

Les actions s'alignent dans une file, exécutée par son propre fil. Elles s'annulaient
auparavant l'une l'autre dans une fenêtre de cinquante millisecondes : trois « volume + »
rapides n'en faisaient qu'un. Les déplacements qui se suivent, eux, s'additionnent —
même trajet, moins de saccades — et comme ce fil n'est pas celui du serveur, une rafale
de joystick ne fait plus attendre un appui de touche derrière elle.

### Repli

Le canal direct, le WebSocket et le ping HTTP sont tentés **en parallèle**, jamais
l'un après l'autre : le premier qui répond gagne. Si le téléphone n'est pas sur le
tailnet — par exemple en passant par le Funnel public du Pi — aucune paire de
candidats ICE ne fonctionne, et le WebSocket puis le HTTP reprennent la main.
