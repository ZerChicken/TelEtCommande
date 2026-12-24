import asyncio
import json
import logging
import os
import queue
import platform
import threading
import time
import webbrowser
from flask import Flask, jsonify, request
import pyautogui
from waitress import serve

from horloge import EcartHorloge

try:
    # Canal WebSocket persistant (pip install websockets) : une seule connexion TCP ouverte en
    # permanence, pas de requête HTTP par mouvement, détection immédiate des coupures.
    import websockets
except ImportError:
    websockets = None

# Désactiver les logs HTTP automatiques pour garder la console propre
# Trois sources écrivaient dans la console — les messages du programme, le
# journal, et les bibliothèques — avec trois présentations différentes, dont
# deux en anglais. Tout passe désormais par la même : [heure] puis une phrase.
logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(message)s',
                    datefmt='%H:%M:%S')

# Ces bibliothèques racontent leur vie intérieure : chemins de cache, adresses
# d'écoute, détails du protocole. Rien que l'utilisateur ait à lire.
for bavarde in ('werkzeug', 'websockets', 'aioice', 'aiortc', 'comtypes', 'waitress'):
    logging.getLogger(bavarde).setLevel(logging.WARNING)

JOURNAL = logging.getLogger('telecommande')


def dire(message):
    """Une ligne pour l'utilisateur, à la même enseigne que le journal."""
    JOURNAL.info(message)

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

app = Flask(__name__)

HTTP_PORT = 5000
WS_PORT = 5001
FICHIER_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')

# Le canal direct (WebRTC) passe par le Pi pour les présentations seulement.
CONFIG_MODELE = {
    "pi": "https://peakberrypi.tail06e17b.ts.net",
    "jeton": ""
}

# Les actions s'exécutent dans leur propre fil, à la file. L'ancienne version les
# faisait s'annuler l'une l'autre dans une fenêtre de 50 ms : trois « volume + »
# rapides n'en faisaient qu'un. Et comme ce fil n'est pas celui du serveur, une
# rafale de joystick ne fait plus attendre un appui de touche derrière elle.
_file_actions = queue.Queue()

ACTIONS_AUTORISEES = (
    'aimant-on',
    'aimant-off',
    'fullscreen',
    'scrollup',
    'scrolldown',
    'pageup',
    'pagedown',
    'enter',
    'up',
    'down',
    'left',
    'right',
    'volumeup',
    'volumedown',
    'volumemute',
    'click',
    'ctrl-w',
    'browser-back',
    'browser-forward',
    'space',
    'sleep',
)

MOVE_PIXELS = 20
# Plafond d'un déplacement par message. Il doit s'accorder exactement avec celui de
# la page (JOYSTICK_ACC_MAX × le multiplicateur de la jauge, soit au plus 400 × 4) :
# plus bas, la jauge poussée à ×4 se trouvait silencieusement tronquée sur les
# rattrapages qui suivent un à-coup réseau.
MOVE_MAX = 1600


def reveiller_curseur():
    """Effectue un micro-mouvement invisible pour forcer le système à réafficher le curseur."""
    try:
        pyautogui.moveRel(1, 0)
        pyautogui.moveRel(-1, 0)
    except Exception:
        pass


@app.after_request
def after_request(response):
    """Ajoute les en-têtes CORS à chaque réponse HTTP sortante."""
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type,Authorization'
    response.headers['Access-Control-Allow-Methods'] = 'GET,PUT,POST,DELETE,OPTIONS'
    # Le navigateur mémorise l'autorisation CORS 24 h au lieu de refaire une requête OPTIONS
    response.headers['Access-Control-Max-Age'] = '86400'
    # Chrome : autorise une page à joindre une adresse du réseau privé (Tailscale)
    response.headers['Access-Control-Allow-Private-Network'] = 'true'
    return response


def charger_config():
    """Lit config.json, et le crée vide à la première exécution."""
    if not os.path.isfile(FICHIER_CONFIG):
        try:
            with open(FICHIER_CONFIG, 'w', encoding='utf-8') as fichier:
                json.dump(CONFIG_MODELE, fichier, indent=4, ensure_ascii=False)
        except OSError:
            pass
        return dict(CONFIG_MODELE)
    try:
        with open(FICHIER_CONFIG, encoding='utf-8') as fichier:
            config = json.load(fichier)
        return {**CONFIG_MODELE, **(config if isinstance(config, dict) else {})}
    except (ValueError, OSError):
        return dict(CONFIG_MODELE)


def lancer_canal_direct(config):
    """Fait patienter l'agent auprès du Pi, prêt à répondre à la prochaine offre.

    C'est de cette attente permanente que vient le retour instantané : quand le
    téléphone se réveille après vingt minutes, l'agent est déjà en ligne, et il
    n'y a plus qu'une offre à déposer et une réponse à relever.
    """
    jeton = (config.get('jeton') or '').strip()
    if not jeton:
        dire(f"Pas de jeton dans {FICHIER_CONFIG} : ce PC n'est jumelé à aucune télécommande.")
        dire("   Pour le jumeler : menu ☰ de la télécommande > Réglages > Jumeler, puis collez le jeton ici.")
        return

    try:
        from agent_webrtc import CanalWebRTC
    except ImportError as erreur:
        dire(f"Connexion à distance impossible, une bibliothèque manque ({erreur}).")
        dire("   Lancez demarrer.bat : il les installe tout seul.")
        return

    canal = CanalWebRTC(config['pi'], jeton, executer_action, deplacer_pointeur)

    def tourner():
        try:
            asyncio.run(canal.tourner())
        except Exception as erreur:
            dire(f"L'écoute des télécommandes s'est arrêtée : {erreur}")

    threading.Thread(target=tourner, daemon=True, name='webrtc').start()
    dire("En attente d'une télécommande.")


def lire_json():
    """Lit le corps JSON même envoyé en text/plain (requête « simple » : aucune requête OPTIONS préalable)."""
    return request.get_json(force=True, silent=True) or {}


def executer_action(genre, charge):
    """Met une action en file. Renvoie False si elle n'est pas recevable."""
    if genre == 'press':
        if charge not in ACTIONS_AUTORISEES:
            return False
    elif genre in ('type', 'url'):
        if not charge:
            return False
    elif genre != 'move':
        return False
    _file_actions.put((genre, charge))
    return True


def deplacer_pointeur(dx, dy):
    if dx or dy:
        _file_actions.put(('move', (int(dx), int(dy))))


def _travailleur():
    """Applique les actions dans l'ordre ; les déplacements qui se suivent se cumulent."""
    while True:
        genre, charge = _file_actions.get()

        if genre == 'move':
            dx, dy = charge
            # Tout ce qui patiente déjà derrière et qui est du déplacement, on l'additionne
            # au lieu de l'appliquer coup par coup : même trajet, moins de saccades.
            suite = None
            while True:
                try:
                    autre = _file_actions.get_nowait()
                except queue.Empty:
                    break
                if autre[0] != 'move':
                    suite = autre
                    break
                dx += autre[1][0]
                dy += autre[1][1]
            _appliquer('move', (dx, dy))
            if suite is not None:
                _appliquer(*suite)
            continue

        _appliquer(genre, charge)


SANS_EFFET_SUR_L_ECRAN = ('volumeup', 'volumedown', 'volumemute',
                          'aimant-on', 'aimant-off', 'sleep')


def _appliquer(genre, charge):
    try:
        if genre == 'move':
            executer_move(charge[0], charge[1])
        elif genre == 'press':
            executer_press(charge)
        elif genre == 'type':
            pyautogui.write(charge, interval=0)
        elif genre == 'url':
            webbrowser.open(charge)
    except Exception as e:
        dire(f"Une commande n'a pas pu être exécutée ({genre}) : {e}")
        return

    # L'écran a pu changer : la liste de l'aimant est à refaire. Les appels se
    # fondent les uns dans les autres, une rafale ne coûte donc qu'un calcul.
    if _aimant is not None and genre in ('press', 'type', 'url'):
        if not (genre == 'press' and charge in SANS_EFFET_SUR_L_ECRAN):
            _aimant.invalider()


# ============================ MODE AIMANT ============================
# Viser un bouton au joystick demande une précision que personne n'a envie de
# fournir. L'aimant presse l'élément le plus proche du curseur plutôt que le
# point exact — et le cadre dit lequel, pour qu'on ne presse jamais à l'aveugle.
# La bascule vit dans la télécommande ; l'agent se contente de retenir son état.

_aimant = None
_presseur = None
_cadre = None
_aimant_actif = True          # par défaut, comme convenu


DELAI_AVANT_EFFACEMENT_S = 2.5
_dernier_mouvement = 0.0


def _veiller_sur_le_cadre():
    """Efface le cadre dès que plus personne ne pilote.

    Il n'apparaissait qu'au déplacement du pointeur, mais rien ne le faisait
    jamais disparaître : la dernière commande reçue le laissait posé sur
    l'écran, indéfiniment, par-dessus des fenêtres qui n'avaient plus rien à
    voir avec lui. De quoi prendre un cadre cyan immobile pour une infection.

    Un fil de garde suffit, et il meurt avec le processus.
    """
    while True:
        time.sleep(0.4)
        if _cadre is None:
            continue
        if _dernier_mouvement and time.monotonic() - _dernier_mouvement > DELAI_AVANT_EFFACEMENT_S:
            _cadre.cacher()


def lancer_aimant():
    """Met en place l'aimant et son cadre. Sans eux, l'agent marche comme avant."""
    global _aimant, _presseur, _cadre
    if platform.system() != 'Windows':
        return
    try:
        import aimant as module_aimant
        from surimpression import Surimpression
    except ImportError as erreur:
        dire(f"Mode aimant indisponible ({erreur}). Lancez demarrer.bat pour l'installer.")
        return

    # UIA rend des pixels physiques. Sans cette déclaration, Windows mentirait
    # au processus sur un écran mis à l'échelle et tout serait décalé.
    module_aimant.preparer_dpi()
    _aimant = module_aimant.Aimant(journaliser=print)
    _presseur = module_aimant.Presseur(journaliser=print)
    _cadre = Surimpression(journaliser=print)
    _aimant.invalider()
    threading.Thread(target=_veiller_sur_le_cadre, name='garde-cadre',
                     daemon=True).start()
    dire("Mode aimant actif : un appui près d'un bouton vise le bouton.")


def _cible_visee():
    """L'élément que presserait un clic maintenant, ou None.

    Le cadre et l'appui passent tous deux par ici : c'est ce qui garantit que
    l'on presse bien ce qui est entouré. Ils décidaient autrefois chacun de
    leur côté, et il leur arrivait de ne pas désigner le même élément.
    """
    if not _aimant_actif or _aimant is None:
        return None
    import aimant as module_aimant
    x, y = module_aimant.position_curseur()
    if _presseur is None:
        return _aimant.plus_proche(x, y)
    return _presseur.choisir(_aimant, x, y)


def _montrer_cible():
    """Tenir le cadre à jour. Appelé à chaque déplacement : ne doit rien coûter."""
    if _cadre is None:
        return
    # Recalculer au seul clic laissait la liste décrire un écran révolu : les
    # contrôles d'un lecteur vidéo n'existent dans l'arbre que tant qu'ils
    # sont affichés. On rafraîchit donc pendant que le curseur bouge, au plus
    # quatre fois par seconde, dans le fil de fond. Rien ne tourne au repos.
    if _aimant_actif and _aimant is not None:
        _aimant.rafraichir_si_vieux()
    global _dernier_mouvement
    _dernier_mouvement = time.monotonic()
    cible = _cible_visee()
    if cible is None:
        _cadre.cacher()
    else:
        _cadre.montrer(cible.gauche, cible.haut, cible.droite, cible.bas)


def _clic_aimante():
    """Tente l'appui aimanté. Rend False pour laisser place au clic ordinaire."""
    cible = _cible_visee()
    if cible is None or _presseur is None:
        return False
    if _presseur.presser(cible):
        return True
    # Sans trace, un repli silencieux ressemblait à un aimant qui ne sert à
    # rien : on dit pourquoi, puis le clic ordinaire suit.
    motif = getattr(_presseur, '_motif_refus', None)
    if motif:
        dire(f"Aimant : clic ordinaire ({motif})")
    return False


def regler_aimant(actif):
    global _aimant_actif
    _aimant_actif = bool(actif)
    if not _aimant_actif and _cadre is not None:
        _cadre.cacher()
    elif _aimant is not None:
        _aimant.invalider()


# Écart avec l'horloge du navigateur, partagé par le repli HTTP : sans connexion
# persistante, il n'y a rien à quoi rattacher un écart par session.
_horloge_http = EcartHorloge()


def verifier_age_et_extraire_t(data=None):
    """Âge de la commande, en secondes, corrigé du décalage d'horloge.

    `ts` est l'horodatage, `t` le type du message. L'ancienne version lisait `t`
    comme un horodatage alors que la page y met déjà le type : le garde-fou des
    cinq secondes ne se déclenchait donc jamais. Et le comparer tel quel à
    l'horloge locale revenait à exiger que les deux montres tombent d'accord à
    cinq secondes près — voir `horloge.py`.
    """
    t_val = request.args.get('ts') if data is None else None
    if not t_val:
        data = data if data is not None else lire_json()
        t_val = data.get('ts') or data.get('timestamp')

    if t_val:
        try:
            return _horloge_http.age(float(t_val))
        except (ValueError, TypeError):
            pass
    return None


def executer_press(action_type):
    """Exécute immédiatement une touche / action système autorisée."""
    match action_type:
        case 'fullscreen':
            pyautogui.press('f')
            reveiller_curseur()
        case 'pageup' | 'scrollup':
            pyautogui.press('pageup')
        case 'pagedown' | 'scrolldown':
            pyautogui.press('pagedown')
        case 'ctrl-w':
            pyautogui.hotkey('ctrl', 'w')
        case 'browser-back':
            pyautogui.hotkey('alt', 'left')
        case 'browser-forward':
            pyautogui.hotkey('alt', 'right')
        case 'aimant-on':
            regler_aimant(True)
        case 'aimant-off':
            regler_aimant(False)
        case 'click':
            reveiller_curseur()
            # L'aimant d'abord ; s'il ne mord pas, le clic tombe où il est.
            if not _clic_aimante():
                pyautogui.click()
        case 'space':
            pyautogui.press('space')
            reveiller_curseur()
        case 'volumemute':
            pyautogui.press('volumemute')
        case 'sleep':
            system_os = platform.system()
            if system_os == 'Windows':
                os.system('rundll32.exe powrprof.dll,SetSuspendState 0,0,0')
            elif system_os == 'Linux':
                os.system('systemctl suspend')
            elif system_os == 'Darwin':
                os.system('pmset sleepnow')
        case 'up':
            pyautogui.moveRel(0, -MOVE_PIXELS)
        case 'down':
            pyautogui.moveRel(0, MOVE_PIXELS)
        case _:
            pyautogui.press(action_type)


def executer_move(dx, dy):
    dx = max(-MOVE_MAX, min(MOVE_MAX, int(dx)))
    dy = max(-MOVE_MAX, min(MOVE_MAX, int(dy)))
    if dx != 0 or dy != 0:
        pyautogui.moveRel(dx, dy)
        # Chercher le plus proche n'est qu'une soustraction sur une liste déjà
        # en mémoire : on peut se le permettre à chaque déplacement.
        _montrer_cible()


# ============================ ROUTES HTTP ============================

@app.route('/ping', methods=['GET'])
def ping():
    """Test de joignabilité ultra léger (aucun corps). Indique aussi le port WebSocket disponible."""
    response = app.response_class(status=204)
    if websockets is not None:
        response.headers['X-WS-Port'] = str(WS_PORT)
        response.headers['Access-Control-Expose-Headers'] = 'X-WS-Port'
    return response


@app.route('/press/<action_type>', methods=['GET', 'POST'])
def press_key(action_type):
    if action_type in ACTIONS_AUTORISEES:
        age = verifier_age_et_extraire_t()
        if age is not None and age > 5.0:
            return jsonify({'status': 'ignored', 'message': 'Action trop ancienne'}), 200

        executer_action('press', action_type)
        return jsonify({'status': 'success'}), 200
    else:
        return jsonify({'status': 'error', 'message': 'Action non autorisée'}), 400


@app.route('/open-url', methods=['POST'])
def open_url():
    try:
        data = lire_json()
        url = data.get('url', '')
        if url:
            age = verifier_age_et_extraire_t(data)
            if age is not None and age > 5.0:
                return jsonify({'status': 'ignored'}), 200
            executer_action('url', url)
            return jsonify({'status': 'success'}), 200
        return jsonify({'status': 'error'}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/type', methods=['POST'])
def type_text():
    try:
        data = lire_json()
        text = data.get('text', '')
        if text:
            age = verifier_age_et_extraire_t(data)
            if age is not None and age > 5.0:
                return jsonify({'status': 'ignored'}), 200
            executer_action('type', text)
            return jsonify({'status': 'success'}), 200
        return jsonify({'status': 'error'}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/move', methods=['POST'])
def move_mouse():
    """EXÉCUTION INSTANTANÉE DIRECTE (Pas de timer) pour une fluidité maximale du joystick."""
    try:
        data = lire_json()
        dx = int(data.get('dx', 0))
        dy = int(data.get('dy', 0))
        if dx != 0 or dy != 0:
            age = verifier_age_et_extraire_t(data)
            if age is not None and age > 5.0:
                return jsonify({'status': 'ignored'}), 200
            deplacer_pointeur(dx, dy)
        return jsonify({'status': 'success'}), 200
    except Exception as e:
        dire(f"La souris n'a pas pu être déplacée : {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500


# ============================ CANAL WEBSOCKET ============================
# Messages JSON reçus :
#   {"t": "ping", "id": n}              -> répond {"t": "pong", "id": n}
#   {"t": "move", "dx": x, "dy": y}     -> déplacement immédiat, sans réponse
#   {"t": "press", "a": "click", "id"}  -> répond {"t": "ok", "id": n}
#   {"t": "type", "text": "...", "id"}  -> répond {"t": "ok", "id": n}
#   {"t": "url", "url": "...", "id"}    -> répond {"t": "ok", "id": n}

async def gerer_client_ws(ws, *_):
    # Par connexion : l'écart d'horloge se réapprend, et les numéros d'ordre
    # repartent de zéro comme ceux de la page.
    horloge = EcartHorloge()
    dernier_seq = 0

    async for brut in ws:
        try:
            msg = json.loads(brut)
        except (ValueError, TypeError):
            continue

        type_msg = msg.get('t')

        # Trop longtemps en route : la commande ne vaut plus rien. L'âge se mesure
        # par écart, jamais en comparant deux horloges murales (voir horloge.py).
        if horloge.perimee(msg.get('ts'), 5.0):
            continue

        # Numéro d'ordre : le canal est ordonné, un simple plus-haut-vu suffit à
        # rendre un renvoi sans danger après une coupure.
        seq = msg.get('seq')
        if isinstance(seq, int) and not isinstance(seq, bool) and type_msg != 'move':
            if seq <= dernier_seq:
                if msg.get('id') is not None:
                    await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
                continue
            dernier_seq = seq

        try:
            if type_msg == 'ping':
                await ws.send(json.dumps({'t': 'pong', 'id': msg.get('id')}))
            elif type_msg == 'move':
                # La file s'en charge dans son propre fil : la réception n'attend jamais
                deplacer_pointeur(msg.get('dx', 0), msg.get('dy', 0))
            elif type_msg == 'press':
                action = msg.get('a', '')
                if executer_action('press', action):
                    await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
                else:
                    await ws.send(json.dumps({'t': 'erreur', 'id': msg.get('id'), 'message': 'Action non autorisée'}))
            elif type_msg == 'type':
                executer_action('type', str(msg.get('text', '')))
                await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
            elif type_msg == 'url':
                executer_action('url', str(msg.get('url', '')))
                await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
        except Exception as e:
            dire(f"Commande reçue par le wifi, mais non exécutée ({type_msg}) : {e}")


def lancer_serveur_ws():
    async def principal():
        # ping_interval : le serveur détecte et ferme les connexions mortes (téléphone en veille, coupure)
        async with websockets.serve(gerer_client_ws, '0.0.0.0', WS_PORT,
                                    ping_interval=10, ping_timeout=10, max_size=64 * 1024):
            await asyncio.Future()

    try:
        asyncio.run(principal())
    except Exception as e:
        dire(f"Le canal wifi temps réel n'a pas pu démarrer : {e}")
        dire("   Un autre agent tourne peut-être déjà. La connexion à distance, elle, fonctionne.")


if __name__ == '__main__':
    dire("Agent démarré.")
    threading.Thread(target=_travailleur, daemon=True, name='actions').start()
    lancer_aimant()
    lancer_canal_direct(charger_config())
    if websockets is not None:
        threading.Thread(target=lancer_serveur_ws, daemon=True).start()
        dire(f"Repli wifi prêt (ports {HTTP_PORT} et {WS_PORT}), si les deux appareils sont sur le même réseau.")
    else:
        dire("Repli wifi indisponible (bibliothèque « websockets » absente).")
    dire("Ctrl+C pour arrêter.")

    # Lancement avec Waitress
    serve(
        app,
        host='0.0.0.0',
        port=HTTP_PORT,
        threads=8,               # Nombre de threads simultanés
        connection_limit=100,    # Nombre max de connexions
        channel_timeout=300,     # Garde les connexions keep-alive ouvertes plus longtemps
        clear_untrusted_proxy_headers=True
    )
