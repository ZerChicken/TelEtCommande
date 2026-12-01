import asyncio
import json
import logging
import os
import platform
import time
import threading
import webbrowser
from flask import Flask, jsonify, request
import pyautogui
from waitress import serve

try:
    # Canal WebSocket persistant (pip install websockets) : une seule connexion TCP ouverte en
    # permanence, pas de requête HTTP par mouvement, détection immédiate des coupures.
    import websockets
except ImportError:
    websockets = None

# Désactiver les logs HTTP automatiques pour garder la console propre
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)
logging.getLogger('websockets').setLevel(logging.ERROR)

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

app = Flask(__name__)

HTTP_PORT = 5000
WS_PORT = 5001

# Gestion des rafales uniquement pour les actions uniques (clics, touches)
_rafale_lock = threading.Lock()
_derniere_action_timer = None
_action_en_attente = None
FENETRE_RAFALE = 0.05

ACTIONS_AUTORISEES = (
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
MOVE_MAX = 400  # Déplacement maximal accepté par message (protège d'un saut après un gel réseau)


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


def lire_json():
    """Lit le corps JSON même envoyé en text/plain (requête « simple » : aucune requête OPTIONS préalable)."""
    return request.get_json(force=True, silent=True) or {}


def planifier_derniere_action(action_func, description="action"):
    global _derniere_action_timer, _action_en_attente

    with _rafale_lock:
        if _derniere_action_timer is not None:
            _derniere_action_timer.cancel()

        _action_en_attente = (action_func, description)

        def _executer():
            global _action_en_attente, _derniere_action_timer
            with _rafale_lock:
                func_to_run = _action_en_attente
                _action_en_attente = None
                _derniere_action_timer = None

            if func_to_run:
                f, desc = func_to_run
                try:
                    f()
                except Exception as e:
                    print(f"[-] Erreur lors de l'exécution de {desc}: {str(e)}")

        _derniere_action_timer = threading.Timer(FENETRE_RAFALE, _executer)
        _derniere_action_timer.start()


def verifier_age_et_extraire_t(data=None):
    t_val = request.args.get('t') if data is None else None
    if not t_val:
        data = data if data is not None else lire_json()
        t_val = data.get('t') or data.get('timestamp')

    if t_val:
        try:
            t_float = float(t_val)
            if t_float > 10**11:
                t_float /= 1000.0
            return time.time() - t_float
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
        case 'click':
            reveiller_curseur()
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

        planifier_derniere_action(lambda: executer_press(action_type), f"action {action_type}")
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
            planifier_derniere_action(lambda: webbrowser.open(url), f"open-url {url}")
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
            planifier_derniere_action(lambda: pyautogui.write(text, interval=0), "type_text")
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
            executer_move(dx, dy)
        return jsonify({'status': 'success'}), 200
    except Exception as e:
        print(f'[-] Erreur lors du déplacement de la souris : {str(e)}')
        return jsonify({'status': 'error', 'message': str(e)}), 500


# ============================ CANAL WEBSOCKET ============================
# Messages JSON reçus :
#   {"t": "ping", "id": n}              -> répond {"t": "pong", "id": n}
#   {"t": "move", "dx": x, "dy": y}     -> déplacement immédiat, sans réponse
#   {"t": "press", "a": "click", "id"}  -> répond {"t": "ok", "id": n}
#   {"t": "type", "text": "...", "id"}  -> répond {"t": "ok", "id": n}
#   {"t": "url", "url": "...", "id"}    -> répond {"t": "ok", "id": n}

async def gerer_client_ws(ws, *_):
    async for brut in ws:
        try:
            msg = json.loads(brut)
        except (ValueError, TypeError):
            continue

        type_msg = msg.get('t')
        try:
            if type_msg == 'ping':
                await ws.send(json.dumps({'t': 'pong', 'id': msg.get('id')}))
            elif type_msg == 'move':
                # Exécuté hors de la boucle réseau pour ne jamais bloquer la réception
                await asyncio.to_thread(executer_move, msg.get('dx', 0), msg.get('dy', 0))
            elif type_msg == 'press':
                action = msg.get('a', '')
                if action in ACTIONS_AUTORISEES:
                    planifier_derniere_action(lambda a=action: executer_press(a), f"action {action}")
                    await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
                else:
                    await ws.send(json.dumps({'t': 'erreur', 'id': msg.get('id'), 'message': 'Action non autorisée'}))
            elif type_msg == 'type':
                texte = str(msg.get('text', ''))
                if texte:
                    planifier_derniere_action(lambda t=texte: pyautogui.write(t, interval=0), "type_text")
                await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
            elif type_msg == 'url':
                url = str(msg.get('url', ''))
                if url:
                    planifier_derniere_action(lambda u=url: webbrowser.open(u), f"open-url {url}")
                await ws.send(json.dumps({'t': 'ok', 'id': msg.get('id')}))
        except Exception as e:
            print(f'[-] Erreur WebSocket ({type_msg}) : {e}')


def lancer_serveur_ws():
    async def principal():
        # ping_interval : le serveur détecte et ferme les connexions mortes (téléphone en veille, coupure)
        async with websockets.serve(gerer_client_ws, '0.0.0.0', WS_PORT,
                                    ping_interval=10, ping_timeout=10, max_size=64 * 1024):
            await asyncio.Future()

    try:
        asyncio.run(principal())
    except Exception as e:
        print(f'[-] Serveur WebSocket arrêté : {e}')


if __name__ == '__main__':
    print('=== PC Remote Control Server Started (Waitress WSGI) ===')
    if websockets is not None:
        threading.Thread(target=lancer_serveur_ws, daemon=True).start()
        print(f'[+] Canal WebSocket actif sur le port {WS_PORT}')
    else:
        print('[!] Module "websockets" absent : canal WebSocket désactivé (pip install websockets).')
    print('Press Ctrl+C to stop the server.')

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
