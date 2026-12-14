# TelEtCommande

TelEtCommande est une interface web ergonomique conçue pour contrôler à distance un PC (clavier, souris, multimédia) depuis un smartphone ou un autre appareil, de manière sécurisée à travers votre réseau Tailscale.

Ce projet est un projet uniquement web codé par Gemini.

---

## Configuration et Installation

### 1. Sur la machine cible (PC à contrôler)

Installez les dépendances Python requises :

```bash
pip install pyautogui flask waitress aiortc aiohttp
```

`aiortc` et `aiohttp` servent au canal direct (WebRTC). Sans eux, l'agent
fonctionne encore, mais seulement par son repli HTTP.
Lancez ensuite le serveur d'écoute sur la machine cible :
```bash
python3 main.py
```
Le serveur s'exécutera sur le port 5000 et acceptera les commandes émises depuis votre réseau Tailscale.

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
   (`config.json` est dans `.gitignore`), et l'adresse IP devient facultative :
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

Exemple de structure d'appel :
```Plaintext
http://<IP_TAILSCALE>:5000/press/fullscreen
```
---

## Le canal direct (WebRTC)

Le téléphone et le PC sont tous deux sur le tailnet, mais c'est le téléphone qui
dort, change de réseau et revient. Lui faire rétablir un chemin à froid, c'est lui
faire payer la reconnexion sur son premier appui de bouton.

Le Pi, qui ne dort jamais, sert donc de bureau des présentations : chacun y dépose
son offre, sa réponse et ses candidats ICE (`telecommande/php/agent.php` côté agent,
`api.php` côté page), puis les deux se parlent en direct, sans plus passer par lui.
Aucun serveur STUN n'est nécessaire — les deux machines ont une adresse du tailnet,
les candidats « host » suffisent, et rien ne part vers un service tiers.

Deux canaux de données, parce qu'ils n'ont pas les mêmes besoins :

* **`commandes`** — ordonné, fiable, avec accusé de réception. Une touche ne se perd pas.
* **`pointeur`** — ni ordonné ni retransmis (`maxRetransmits: 0`). Un déplacement de
  joystick périmé est abandonné plutôt que renvoyé, et surtout ne bloque pas les
  suivants : c'est le défaut de TCP qui faisait saccader puis rattraper le curseur.

L'agent attend en permanence auprès du Pi, qu'un téléphone soit là ou non. Quand
le téléphone revient après vingt minutes, l'agent est déjà en ligne : il n'y a
qu'une offre à déposer et une réponse à relever.

### Convention des messages

`t` est le **type** du message (`press`, `move`, `type`, `url`, `ping`) et `ts` son
**horodatage** en millisecondes. L'agent refuse tout ce qui a plus de cinq secondes,
si bien qu'un retour de sommeil ne rejoue jamais une vieille commande. (L'ancienne
version lisait `t` comme un horodatage alors que la page y mettait déjà le type :
le garde-fou ne se déclenchait jamais.)

### Repli

Le canal direct, le WebSocket et le ping HTTP sont tentés **en parallèle**, jamais
l'un après l'autre : le premier qui répond gagne. Si le téléphone n'est pas sur le
tailnet — par exemple en passant par le Funnel public — aucune paire de candidats
ICE ne fonctionne, et le repli HTTP sur le port 5000 reprend la main.
