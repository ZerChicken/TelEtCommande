import asyncio
import json
import logging
import os
import platform
import queue
import threading
import time
import webbrowser

import pyautogui
from flask import Flask, jsonify, request
from waitress import serve

# Désactiver les logs HTTP automatiques pour garder la console propre
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)
logging.basicConfig(level=logging.INFO, format='%(asctime)s  %(message)s', datefmt='%H:%M:%S')

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

app = Flask(__name__)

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
AGE_MAX_S = 5.0            # au-delà, une commande est périmée : elle ne se rejoue pas
FICHIER_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')


# ==========================================================================
# CONFIGURATION
# ==========================================================================

CONFIG_MODELE = {
    "pi": "https://peakberrypi.tail06e17b.ts.net",
    "jeton": ""
}


def charger_config():
    """Lit config.json, et le crée vide à la première exécution."""
    if not os.path.isfile(FICHIER_CONFIG):
        with open(FICHIER_CONFIG, 'w', encoding='utf-8') as fichier:
            json.dump(CONFIG_MODELE, fichier, indent=4, ensure_ascii=False)
        return dict(CONFIG_MODELE)
    try:
        with open(FICHIER_CONFIG, encoding='utf-8') as fichier:
            config = json.load(fichier)
        return {**CONFIG_MODELE, **(config if isinstance(config, dict) else {})}
    except (ValueError, OSError):
        return dict(CONFIG_MODELE)


# ==========================================================================
# EXÉCUTION DES ACTIONS : UN SEUL FIL, UNE FILE D'ATTENTE

# L'ancienne version annulait l'action précédente dans une fenêtre de 50 ms :
# trois « volume + » rapides n'en faisaient qu'un. Une file les exécute toutes,
# dans l'ordre, et hors des threads du serveur HTTP — si bien qu'une rafale de
# joystick ne fait plus attendre un appui de touche derrière elle.
# ==========================================================================

_file_actions = queue.Queue()


def reveiller_curseur():
    """Micro-mouvement invisible, pour forcer le système à réafficher le curseur."""
    try:
        pyautogui.moveRel(1, 0)
        pyautogui.moveRel(-1, 0)
    except Exception:
        pass


def appliquer_touche(action_type):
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
            systeme = platform.system()
            if systeme == 'Windows':
                os.system('rundll32.exe powrprof.dll,SetSuspendState 0,0,0')
            elif systeme == 'Linux':
                os.system('systemctl suspend')
            elif systeme == 'Darwin':
                os.system('pmset sleepnow')
        case 'up':
            pyautogui.moveRel(0, -MOVE_PIXELS)
        case 'down':
            pyautogui.moveRel(0, MOVE_PIXELS)
        case _:
            pyautogui.press(action_type)


def _travailleur():
    """Applique les actions dans l'ordre ; les déplacements successifs se cumulent."""
    while True:
        genre, charge = _file_actions.get()

        if genre == 'move':
            dx, dy = charge
            # Tout ce qui attend déjà derrière est du déplacement : on l'additionne
            # plutôt que de l'appliquer coup par coup — même trajet, moins de saccades.
            while True:
                try:
                    suivant_genre, suivant_charge = _file_actions.get_nowait()
                except queue.Empty:
                    break
                if suivant_genre != 'move':
                    _executer(suivant_genre, suivant_charge)
                    break
                dx += suivant_charge[0]
                dy += suivant_charge[1]
            if dx or dy:
                try:
                    pyautogui.moveRel(dx, dy)
                except Exception as erreur:
                    print(f'[-] Erreur lors du déplacement de la souris : {erreur}')
            continue

        _executer(genre, charge)


def _executer(genre, charge):
    try:
        if genre == 'press':
            appliquer_touche(charge)
        elif genre == 'type':
            pyautogui.write(charge, interval=0)
        elif genre == 'url':
            webbrowser.open(charge)
    except Exception as erreur:
        print(f"[-] Erreur lors de l'exécution de {genre} : {erreur}")


def executer_action(genre, charge):
    """Met une action en file. Renvoie False si elle n'est pas recevable."""
    if genre == 'press' and charge not in ACTIONS_AUTORISEES:
        return False
    if genre in ('type', 'url') and not charge:
        return False
    if genre not in ('press', 'type', 'url'):
        return False
    _file_actions.put((genre, charge))
    return True


def deplacer_pointeur(dx, dy):
    if dx or dy:
        _file_actions.put(('move', (dx, dy)))


# ==========================================================================
# REPLI HTTP (quand le canal direct n'est pas disponible)
# ==========================================================================

@app.after_request
def after_request(response):
    """Ajoute les en-têtes CORS à chaque réponse HTTP sortante."""
    response.headers.add('Access-Control-Allow-Origin', '*')
    response.headers.add('Access-Control-Allow-Headers', 'Content-Type,Authorization')
    response.headers.add('Access-Control-Allow-Methods', 'GET,PUT,POST,DELETE,OPTIONS')
    return response


@app.route('/ping', methods=['GET'])
def ping():
    """204 : la page sait qu'elle parle à un serveur récent et cesse alors
    d'envoyer ses corps en application/json — ce qui lui épargne, sur chaque
    commande, la requête OPTIONS préalable imposée par le contrôle d'origine."""
    return '', 204


def age_de_la_requete():
    """Âge de la commande, en secondes. `ts` est l'horodatage ; `t`, le type.

    L'ancienne version lisait `t` comme un horodatage alors que la page y met
    le type du message : le garde-fou ne se déclenchait jamais.
    """
    valeur = request.args.get('ts')
    if not valeur and request.is_json:
        valeur = (request.get_json(silent=True) or {}).get('ts')
    if valeur is None:
        return None
    try:
        horodatage = float(valeur)
    except (ValueError, TypeError):
        return None
    if horodatage > 10 ** 11:        # millisecondes
        horodatage /= 1000.0
    return time.time() - horodatage


def perimee():
    age = age_de_la_requete()
    return age is not None and age > AGE_MAX_S


@app.route('/press/<action_type>', methods=['GET', 'POST'])
def press_key(action_type):
    if action_type not in ACTIONS_AUTORISEES:
        return jsonify({'status': 'error', 'message': 'Action non autorisée'}), 400
    if perimee():
        return jsonify({'status': 'ignored', 'message': 'Action trop ancienne'}), 200
    executer_action('press', action_type)
    return jsonify({'status': 'success'}), 200


@app.route('/open-url', methods=['POST'])
def open_url():
    url = (request.get_json(silent=True) or {}).get('url', '')
    if not url:
        return jsonify({'status': 'error'}), 400
    if perimee():
        return jsonify({'status': 'ignored'}), 200
    executer_action('url', url)
    return jsonify({'status': 'success'}), 200


@app.route('/type', methods=['POST'])
def type_text():
    texte = (request.get_json(silent=True) or {}).get('text', '')
    if not texte:
        return jsonify({'status': 'error'}), 400
    if perimee():
        return jsonify({'status': 'ignored'}), 200
    executer_action('type', texte)
    return jsonify({'status': 'success'}), 200


@app.route('/move', methods=['POST'])
def move_mouse():
    donnees = request.get_json(silent=True) or {}
    try:
        dx = int(donnees.get('dx', 0))
        dy = int(donnees.get('dy', 0))
    except (ValueError, TypeError):
        return jsonify({'status': 'error'}), 400
    if perimee():
        return jsonify({'status': 'ignored'}), 200
    deplacer_pointeur(dx, dy)
    return jsonify({'status': 'success'}), 200


# ==========================================================================
# DÉMARRAGE
# ==========================================================================

def servir_http():
    serve(
        app,
        host='0.0.0.0',
        port=5000,
        threads=8,
        connection_limit=100,
        clear_untrusted_proxy_headers=True,
        _quiet=True,
    )


def main():
    config = charger_config()

    threading.Thread(target=_travailleur, daemon=True, name='actions').start()
    threading.Thread(target=servir_http, daemon=True, name='http').start()
    print('=== TelEtCommande : repli HTTP en écoute sur le port 5000 ===')

    jeton = (config.get('jeton') or '').strip()
    if not jeton:
        print(f"[!] Aucun jeton dans {FICHIER_CONFIG}.")
        print("    Ouvrez le menu ☰ de la télécommande, « Jumeler ce PC », et recopiez le jeton ici.")
        print("    En attendant, seul le repli HTTP fonctionne (ni canal direct, ni retour instantané).")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return

    try:
        from agent_webrtc import CanalWebRTC
    except ImportError as erreur:
        print(f"[!] Canal direct indisponible ({erreur}). Installez : pip install aiortc aiohttp")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return

    canal = CanalWebRTC(config['pi'], jeton, executer_action, deplacer_pointeur)
    print(f"=== Canal direct : en attente auprès de {config['pi']} ===")
    print('Ctrl+C pour arrêter.')
    try:
        asyncio.run(canal.tourner())
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
