# -*- coding: utf-8 -*-
"""Le cadre qui dit ce qui sera pressé.

Sans lui, le mode aimant serait inquiétant : on appuie, et quelque chose
d'autre que ce qu'on visait se déclenche. Avec lui, la règle devient lisible —
**cadre affiché, l'aimant mordra ; pas de cadre, ce sera un clic ordinaire**.
C'est ce qui lève l'ambiguïté du repli, et c'est pourquoi ce cadre n'est pas un
ornement mais une pièce portante.

On n'utilise surtout pas le focus clavier pour obtenir l'anneau que dessine le
navigateur : donner le focus par programme le fait défiler jusqu'à l'élément, et
la page sauterait à chaque mouvement du curseur. D'où cette fenêtre à nous.

Elle est sans bordure, toujours au-dessus, et traversante aux clics : le curseur
passe au travers comme si elle n'existait pas. Elle n'a que la taille de la
cible, afin de ne pas étendre une surface transparente sur tout l'écran.
"""

import ctypes
import queue
import threading

COULEUR_FOND = '#010101'       # repeint en transparent ; pas un noir pur, que
                               # l'on risquerait de rencontrer dans un vrai dessin
COULEUR_CADRE = '#19e3ff'
EPAISSEUR = 3
MARGE = 5                      # le cadre entoure la cible sans la masquer
PERIODE_MS = 33                # ~30 images par seconde : le cadre colle au curseur

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020     # les clics la traversent
WS_EX_NOACTIVATE = 0x08000000      # elle ne prend jamais le focus
WS_EX_TOOLWINDOW = 0x00000080      # ni barre des tâches, ni Alt+Tab
GA_ROOT = 2


class Surimpression:
    """Un cadre que l'on déplace. Tout le dialogue passe par une file, parce que
    Tk n'accepte d'ordres que du fil qui l'a créé."""

    def __init__(self, journaliser=None):
        self._ordres = queue.Queue()
        self._journaliser = journaliser or (lambda message: None)
        self._disponible = threading.Event()
        self._fil = threading.Thread(target=self._tourner, name='surimpression', daemon=True)
        self._fil.start()

    # -- ce que l'extérieur appelle ---------------------------------------

    def montrer(self, gauche, haut, droite, bas):
        self._ordres.put(('montrer', (int(gauche), int(haut), int(droite), int(bas))))

    def cacher(self):
        self._ordres.put(('cacher', None))

    def arreter(self):
        self._ordres.put(('arreter', None))

    @property
    def disponible(self):
        return self._disponible.is_set()

    # -- le fil qui possède la fenêtre -------------------------------------

    def _tourner(self):
        try:
            import tkinter as tk
        except ImportError as erreur:
            self._journaliser(f'[surimpression] indisponible : {erreur}')
            return

        try:
            racine = tk.Tk()
            racine.overrideredirect(True)
            racine.attributes('-topmost', True)
            racine.configure(bg=COULEUR_FOND)
            racine.attributes('-transparentcolor', COULEUR_FOND)
            racine.geometry('10x10+0+0')
            toile = tk.Canvas(racine, bg=COULEUR_FOND, highlightthickness=0, bd=0)
            toile.pack(fill='both', expand=True)
            racine.withdraw()
            racine.update_idletasks()
            self._rendre_traversante(racine)
        except Exception as erreur:
            self._journaliser(f'[surimpression] impossible à créer : {erreur}')
            return

        self._disponible.set()
        etat = {'visible': False, 'cadre': None}

        def battre():
            try:
                while True:
                    ordre, charge = self._ordres.get_nowait()
                    if ordre == 'arreter':
                        racine.destroy()
                        return
                    if ordre == 'cacher':
                        if etat['visible']:
                            racine.withdraw()
                            etat['visible'] = False
                            etat['cadre'] = None
                    elif ordre == 'montrer':
                        self._placer(racine, toile, etat, charge)
            except queue.Empty:
                pass
            except Exception as erreur:
                self._journaliser(f'[surimpression] {erreur}')
            racine.after(PERIODE_MS, battre)

        racine.after(PERIODE_MS, battre)
        try:
            racine.mainloop()
        finally:
            # Tk veut être défait par le fil qui l'a créé. Sans ces mises à
            # néant, l'objet survit à la boucle, et le ramasse-miettes le
            # libère depuis un autre fil en se plaignant à la sortie.
            self._disponible.clear()
            try:
                racine.destroy()
            except Exception:
                pass
            battre = None
            toile = None
            racine = None

    def _placer(self, racine, toile, etat, cadre):
        if etat['cadre'] == cadre:
            if not etat['visible']:
                racine.deiconify()
                etat['visible'] = True
            return                      # même cible : rien à redessiner

        gauche, haut, droite, bas = cadre
        largeur = max(1, droite - gauche) + 2 * MARGE
        hauteur = max(1, bas - haut) + 2 * MARGE
        racine.geometry(f'{largeur}x{hauteur}+{gauche - MARGE}+{haut - MARGE}')
        toile.delete('all')
        demi = EPAISSEUR / 2
        toile.create_rectangle(demi, demi, largeur - demi, hauteur - demi,
                               outline=COULEUR_CADRE, width=EPAISSEUR)
        if not etat['visible']:
            racine.deiconify()
            etat['visible'] = True
        racine.lift()
        etat['cadre'] = cadre

    @staticmethod
    def _rendre_traversante(racine):
        """Les clics doivent passer au travers, sans quoi le cadre intercepterait
        précisément ce qu'il sert à désigner."""
        hwnd = ctypes.windll.user32.GetAncestor(racine.winfo_id(), GA_ROOT)
        if not hwnd:
            hwnd = racine.winfo_id()
        actuel = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ctypes.windll.user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            actuel | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)


if __name__ == '__main__':
    import time
    cadre = Surimpression(journaliser=print)
    time.sleep(1.0)
    print('disponible :', cadre.disponible)
    largeur = ctypes.windll.user32.GetSystemMetrics(0)
    hauteur = ctypes.windll.user32.GetSystemMetrics(1)
    print('Le cadre va parcourir quatre positions, deux secondes chacune.')
    for x, y in ((120, 160), (largeur - 400, 220), (200, hauteur - 320), (largeur // 2, hauteur // 2)):
        cadre.montrer(x, y, x + 220, y + 60)
        time.sleep(2.0)
    cadre.cacher()
    time.sleep(0.6)
    cadre.arreter()
    print('fini')
