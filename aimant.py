# -*- coding: utf-8 -*-
"""Mode aimant : savoir ce qu'il y a autour du curseur.

Viser un bouton de quarante pixels avec un joystick de téléphone est pénible.
L'aimant supprime l'exigence de précision : on approche, et c'est l'élément le
plus proche qui est pressé.

La difficulté est que l'agent est aveugle. Il déplace un curseur, mais ne sait
rien de ce qui est affiché. UIA, la couche d'accessibilité de Windows, lui donne
cette vue — à condition de ne pas la payer trop cher.

D'où le partage retenu :

  — reconstruire la liste des éléments coûte une trentaine de millisecondes,
    mesurées. C'est trop pour le faire à chaque déplacement du curseur, qui en
    produit vingt par seconde. Cela se fait donc dans un fil séparé, et
    seulement quand une action a pu changer l'écran : un clic, un défilement,
    une touche.
  — entre deux reconstructions, trouver le plus proche n'est que de
    l'arithmétique sur une liste déjà en mémoire. Gratuit, donc permanent : le
    cadre de visée peut suivre le curseur sans rien coûter.

Un cache peut mentir — la page a changé sans qu'on le sache. C'est pourquoi on
vérifie au moment d'appuyer, par un seul appel direct d'une à deux
millisecondes. Un cache périmé coûte alors un cadre faux, jamais un appui faux.

Attention : Chromium ne construit l'arbre d'accessibilité de ses pages que
lancé avec --force-renderer-accessibility (voir brave-aimant.bat). Sans ce
drapeau, ce module ne verra que l'habillage du navigateur.
"""

import ctypes
import math
import os
import threading
import time
from ctypes import wintypes

JOURNAL_PREFIXE = '[aimant]'

# --- Réglages ------------------------------------------------------------

# Au-delà, on considère qu'il n'y a rien à viser : mieux vaut un clic ordinaire
# qu'un aimant qui désigne toujours quelque chose, même au milieu du vide.
# Quatre-vingts pixels s'étaient révélés trop stricts : viser « à côté dans le
# vide » tombait souvent hors de portée, et il ne se passait alors rien du
# tout. Ce qui protège les vraies cibles, ce n'est pas l'étroitesse du rayon,
# c'est l'échappatoire ci-dessous : le curseur posé sur quelque chose de
# compact et d'agissant l'emporte toujours.
RAYON_MAX_PX = 120
# Au-delà de cette part de la fenêtre, un élément « agissant » est un
# conteneur, pas un bouton : une carte, une vignette, une rangée entière. Le
# vide à l'intérieur d'une telle chose reste du vide, et l'aimant doit y jouer.
PART_MAX_CIBLE_DIRECTE = 0.02

# Un élément qui couvre presque toute la fenêtre est un conteneur — le document
# lui-même, un panneau. Il serait « sous le curseur » en permanence et gagnerait
# toujours. On l'écarte.
PART_MAX_DE_LA_FENETRE = 0.35

# Un élément minuscule est le plus souvent un artefact de mise en page.
AIRE_MIN_PX = 64

# La seconde passe rattrape ce qui s'anime : un panneau qui glisse, une page qui
# finit de se peindre. Au-delà, on ne court plus après.
DELAI_SECONDE_PASSE_S = 0.35

# Garde-fou : on ne traite pas une liste démesurée.
ELEMENTS_MAX = 800

# --- Constantes UIA ------------------------------------------------------

PROP_RECTANGLE = 30001
PROP_TYPE = 30003
PROP_NOM = 30005
PROP_FOCALISABLE = 30009
PROP_HORS_ECRAN = 30022
PROP_ID_EXECUTION = 30000
PORTEE_DESCENDANTS = 4
MODE_SANS_REFERENCE = 0
# MOTIF_INVOCATION a disparu avec les deux usages qui s'en servaient : l'appui,
# qui passe maintenant par un vrai clic, et le test « ceci a-t-il un effet »,
# dont la largeur faisait taire l'aimant partout.
TYPE_DOCUMENT = 50030
# Un élément de ces types fait quelque chose quand on le presse, même s'il
# n'est pas tabulable et n'entre donc pas dans la liste de l'aimant.
TYPES_ACTIONNABLES = frozenset({
    50000,  # bouton
    50002,  # case à cocher
    50003,  # liste déroulante
    50004,  # champ de saisie
    50005,  # lien
    50007,  # élément de liste
    50011,  # entrée de menu
    50013,  # bouton radio
    50015,  # curseur de réglage
    50019,  # onglet
    50031,  # bouton à deux parties
})
# Ce que l'aimant recense, lui : les choses sur lesquelles on appuie. Les
# champs de saisie, les listes déroulantes et les curseurs de réglage en sont
# exclus — on ne « vise » pas un champ de texte, et les énumérer par centaines
# sur une page de catalogue coûterait cher pour rien. Ils restent honorés par
# l'échappatoire, lorsque le curseur repose dessus.
TYPES_VISES = frozenset({50000, 50002, 50005, 50011, 50013, 50019, 50031})
# Et voici ce qui, à l'inverse, doit faire taire l'aimant : ce qu'il ne vise
# jamais mais sur quoi on clique quand même. Poser le curseur dans un champ de
# texte pour y écrire, et se voir presser le bouton d'à côté, serait pire que
# tout. Ce sont exactement les types qu'on a exclus de la liste.
TYPES_SANS_AIMANT = frozenset(TYPES_ACTIONNABLES - TYPES_VISES)
# On ne remonte que de deux crans pour cette question : le plus profond sous le
# curseur est souvent le texte intérieur du champ, son parent le champ. Au-delà
# on quitte ce sur quoi on a vraiment appuyé.
PROFONDEUR_CIBLE_DIRECTE = 2
# Un document qui couvre au moins cette part de la fenêtre est la page : on
# part de lui, ce qui écarte d'un coup tout l'habillage du navigateur.
PART_MIN_DOCUMENT = 0.40
# Un élément qui en contient un autre au moins ce nombre de fois plus petit est
# un conteneur, pas une cible.
FACTEUR_CONTENEUR = 2.0
# Pendant un déplacement, on ne reconstruit pas plus souvent que cela.
DELAI_RAFRAICHISSEMENT_MS = 250
# On ne se plaint pas plus souvent que cela d'une liste vide.
DELAI_ENTRE_PLAINTES_S = 15.0          # UIA_InvokePatternId
COINIT_MULTITHREADED = 0x0

user32 = ctypes.windll.user32


def preparer_dpi():
    """À appeler une fois, avant toute mesure.

    UIA rend des pixels physiques. Si le processus n'est pas déclaré conscient
    de la mise à l'échelle, Windows lui ment sur les coordonnées et tout se
    retrouve décalé d'un quart sur un écran à 125 %.
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)      # par moniteur
        return True
    except Exception:
        try:
            return bool(ctypes.windll.user32.SetProcessDPIAware())
        except Exception:
            return False


def _creer_uia():
    """Une instance d'UIA pour le fil courant.

    Les pointeurs COM ne traversent pas les cloisons entre fils sans précaution.
    Plutôt que de les partager, chaque fil crée la sienne et ne publie que des
    données simples.
    """
    import comtypes
    try:
        comtypes.CoInitializeEx(COINIT_MULTITHREADED)
    except Exception:
        pass                      # déjà initialisé pour ce fil : très bien
    from comtypes.client import CreateObject, GetModule
    GetModule('UIAutomationCore.dll')
    from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation
    return CreateObject(CUIAutomation, interface=IUIAutomation)


def position_curseur():
    """Où est le curseur, en pixels physiques."""
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def fenetre_sous(x, y):
    """La fenêtre de premier niveau sous ce point, ou la fenêtre active."""
    point = wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(point)
    if hwnd:
        racine = user32.GetAncestor(hwnd, 2)               # GA_ROOT
        if racine:
            return racine
    return user32.GetForegroundWindow()


class Element:
    """Un élément visé, réduit à ce qui sert. Aucun objet COM ici."""

    __slots__ = ('identifiant', 'gauche', 'haut', 'droite', 'bas', 'type')

    def __init__(self, identifiant, gauche, haut, droite, bas, type_):
        self.identifiant = identifiant
        self.gauche, self.haut, self.droite, self.bas = gauche, haut, droite, bas
        self.type = type_

    @property
    def aire(self):
        return max(1, (self.droite - self.gauche) * (self.bas - self.haut))

    @property
    def centre(self):
        return (self.gauche + self.droite) // 2, (self.haut + self.bas) // 2

    def distance(self, x, y):
        """Distance au rectangle, et non à son centre.

        Une ligne de liste large de huit cents pixels a son centre très loin
        alors que le curseur est posé dessus. On mesure donc l'écart au bord,
        nul dès que le point est à l'intérieur.
        """
        dx = max(self.gauche - x, 0, x - self.droite)
        dy = max(self.haut - y, 0, y - self.bas)
        return math.hypot(dx, dy)

    def __repr__(self):
        return (f'<Element type={self.type} '
                f'{self.droite - self.gauche}x{self.bas - self.haut} '
                f'en ({self.gauche},{self.haut})>')


def _identifiant_de(brut):
    """L'identité d'un élément, lue dans le cache.

    Avec AutomationElementMode à None, l'élément rendu n'a plus de référence
    vivante : GetRuntimeId(), qui est un appel au fournisseur, échoue. Il faut
    donc demander l'identifiant comme une propriété mise en cache — et c'est
    tout l'intérêt de ce mode, qui est aussi le plus rapide.
    """
    try:
        valeur = brut.GetCachedPropertyValue(PROP_ID_EXECUTION)
    except Exception:
        valeur = None
    if valeur is None:
        try:
            valeur = brut.GetRuntimeId()
        except Exception:
            return None
    try:
        return tuple(valeur)
    except TypeError:
        return (valeur,)


def _sans_les_conteneurs(elements):
    """Écarte les éléments qui en contiennent un autre, bien plus petit.

    Une bannière de 1434x160 englobait le lien de 113x20 qu'elle porte. Le
    curseur tombant dedans, sa distance valait zéro et elle l'emportait sur
    tout bouton voisin : le cadre se posait sur la bannière pendant que le
    clic, lui, visait ailleurs. Un conteneur n'est jamais ce qu'on veut
    presser, donc on le retire.
    """
    if len(elements) < 2:
        return elements
    gardes = []
    for grand in elements:
        conteneur = False
        for petit in elements:
            if petit is grand:
                continue
            if (grand.gauche <= petit.gauche and grand.haut <= petit.haut
                    and grand.droite >= petit.droite and grand.bas >= petit.bas
                    and grand.aire >= petit.aire * FACTEUR_CONTENEUR):
                conteneur = True
                break
        if not conteneur:
            gardes.append(grand)
    return gardes or elements


class Aimant:
    """Tient à jour la liste des éléments visables, et désigne le plus proche."""

    def __init__(self, journaliser=None):
        self._verrou = threading.Lock()
        self._elements = []
        self._fenetre = None
        self._fenetre_forcee = None
        self._derniere_duree_ms = 0.0
        self._dernier_calcul = 0.0
        self._dernier_cri = 0.0
        self._reveil = threading.Event()
        self._vivant = True
        self._journaliser = journaliser or (lambda message: None)
        self._fil = threading.Thread(target=self._tourner, name='aimant', daemon=True)
        self._fil.start()

    # -- ce que l'extérieur appelle ---------------------------------------

    def forcer_fenetre(self, hwnd):
        """Recenser cette fenêtre plutôt que celle sous le curseur.

        En service normal, la fenêtre sous le curseur est la bonne : c'est là
        que le clic tombera. Mais pour éprouver le module, dépendre de la
        position physique de la souris rend l'essai capricieux.
        """
        self._fenetre_forcee = hwnd

    def invalider(self):
        """Quelque chose a pu changer l'écran : reconstruire.

        Les appels se fondent les uns dans les autres. Une rafale de clics ne
        lance pas une rafale de reconstructions — et surtout, elle n'annule pas
        sans cesse celle en cours, ce qui ne produirait jamais de liste.
        """
        self._reveil.set()

    def rafraichir_si_vieux(self, delai_ms=DELAI_RAFRAICHISSEMENT_MS):
        """Reconstruit si la liste date, sans jamais sonder dans le vide.

        Recalculer au seul clic ne suffisait pas : les contrôles d'un lecteur
        vidéo n'existent dans l'arbre que pendant qu'ils sont affichés, et le
        volume s'y présentait même en 0x0. La liste décrivait donc un écran
        révolu. On reconstruit pendant que le curseur bouge — jamais quand il
        ne se passe rien, ce qui laisse la machine tranquille au repos.
        """
        with self._verrou:
            age = (time.perf_counter() - self._dernier_calcul) * 1000
        if age >= delai_ms:
            self.invalider()

    def element_connu(self, identifiants):
        """Celui de ces identifiants qui figure dans la liste, s'il y en a un."""
        with self._verrou:
            elements = self._elements
        for element in elements:
            if element.identifiant in identifiants:
                return element
        return None

    def plus_proche(self, x, y):
        """L'élément le plus proche de ce point, ou None s'il n'y a rien."""
        with self._verrou:
            elements = self._elements
        meilleur, meilleure_cle = None, None
        for element in elements:
            distance = element.distance(x, y)
            if distance > RAYON_MAX_PX:
                continue
            # À égale distance — typiquement imbriqués sous le curseur — le plus
            # petit l'emporte : c'est le bouton, pas la barre qui le contient.
            cle = (distance, element.aire)
            if meilleure_cle is None or cle < meilleure_cle:
                meilleur, meilleure_cle = element, cle
        return meilleur

    def etat(self):
        with self._verrou:
            return {'elements': len(self._elements),
                    'fenetre': self._fenetre,
                    'duree_ms': round(self._derniere_duree_ms, 1)}

    def arreter(self):
        self._vivant = False
        self._reveil.set()

    # -- le fil de fond ----------------------------------------------------

    def _tourner(self):
        try:
            uia = _creer_uia()
        except Exception as erreur:
            self._journaliser(f'{JOURNAL_PREFIXE} indisponible : {erreur}')
            return
        conditions = self._conditions(uia)
        requete = self._requete(uia)

        while self._vivant:
            self._reveil.wait()
            if not self._vivant:
                return
            self._reveil.clear()

            self._reconstruire(uia, conditions, requete)

            # Seconde passe : ce qui s'anime n'est pas encore en place au moment
            # du clic. Si un nouvel appel arrive entre-temps, il la remplace.
            if self._reveil.wait(DELAI_SECONDE_PASSE_S):
                continue
            self._reconstruire(uia, conditions, requete)

    @staticmethod
    def _conditions(uia):
        # Filtrer ici plutôt qu'en Python : ce qu'on écarte n'est jamais
        # transporté entre les processus.
        #
        # La liste n'acceptait que ce qui est tabulable, et c'était la cause
        # de l'inconstance qu'on reprochait à l'aimant. Les pages sont pleines
        # de `div role="button"` sans tabindex : elles ne lui apparaissaient
        # pas. Sur une telle page la liste était tout simplement VIDE — rien à
        # viser, donc rien ne se passait — tandis qu'ailleurs, où les boutons
        # sont de vrais boutons, il fonctionnait très bien. Un coup oui, un
        # coup non, sans que rien ne le laisse deviner.
        #
        # On accepte donc aussi ce que la page déclare comme actionnable. Les
        # conteneurs ainsi recueillis — une carte entière porte souvent
        # role="button" — sont écartés ensuite par _sans_les_conteneurs.
        vise = uia.CreatePropertyCondition(PROP_FOCALISABLE, True)
        for genre in sorted(TYPES_VISES):
            vise = uia.CreateOrCondition(
                vise, uia.CreatePropertyCondition(PROP_TYPE, genre))

        # Puis on retranche ce que l'aimant ne doit jamais viser. Les exclure
        # du seul volet des types ne suffisait pas : un champ de saisie est
        # tabulable, et rentrait donc par la porte de la focalisabilité. On
        # voyait alors l'aimant sauter sur le champ depuis le vide voisin,
        # au détriment du bouton pourtant plus proche.
        for genre in sorted(TYPES_SANS_AIMANT):
            vise = uia.CreateAndCondition(
                vise,
                uia.CreateNotCondition(
                    uia.CreatePropertyCondition(PROP_TYPE, genre)))

        return uia.CreateAndCondition(
            vise,
            uia.CreatePropertyCondition(PROP_HORS_ECRAN, False))

    @staticmethod
    def _requete(uia):
        # Sans requête de cache, lire quatre propriétés sur trois cents
        # éléments coûte mille deux cents allers-retours entre processus. Avec,
        # un seul : mesuré quatre fois plus rapide, et bien davantage sur une
        # page chargée.
        requete = uia.CreateCacheRequest()
        for propriete in (PROP_RECTANGLE, PROP_TYPE, PROP_ID_EXECUTION):
            requete.AddProperty(propriete)
        requete.AutomationElementMode = MODE_SANS_REFERENCE
        return requete

    def _reconstruire(self, uia, conditions, requete):
        depart = time.perf_counter()
        if self._fenetre_forcee:
            hwnd = self._fenetre_forcee
        else:
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            hwnd = fenetre_sous(point.x, point.y)
        if not hwnd:
            return

        cadre = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(cadre))
        aire_fenetre = max(1, (cadre.right - cadre.left) * (cadre.bottom - cadre.top))
        aire_plafond = aire_fenetre * PART_MAX_DE_LA_FENETRE

        racine = uia.ElementFromHandle(hwnd)
        # L'habillage du navigateur — onglets, barre d'adresse, extensions,
        # boutons de fenêtre — pesait une trentaine d'éléments contre dix-sept
        # pour la page. Il noyait les vraies cibles et n'en est jamais une.
        # Quand la fenêtre contient un document assez grand pour être la page,
        # on part de lui.
        try:
            document = racine.FindFirst(
                PORTEE_DESCENDANTS,
                uia.CreatePropertyCondition(PROP_TYPE, TYPE_DOCUMENT))
            if document is not None:
                bornes = document.CurrentBoundingRectangle
                aire_doc = ((bornes.right - bornes.left)
                            * (bornes.bottom - bornes.top))
                if aire_doc >= aire_fenetre * PART_MIN_DOCUMENT:
                    racine = document
                    aire_plafond = aire_doc * PART_MAX_DE_LA_FENETRE
        except Exception:
            pass      # pas de document : on garde la fenêtre entière

        try:
            trouves = racine.FindAllBuildCache(
                PORTEE_DESCENDANTS, conditions, requete)
        except Exception as erreur:
            self._journaliser(f'{JOURNAL_PREFIXE} lecture impossible : {erreur}')
            return

        elements, echecs, dernier_echec = [], 0, None
        for indice in range(min(trouves.Length, ELEMENTS_MAX)):
            try:
                brut = trouves.GetElement(indice)
                rectangle = brut.CachedBoundingRectangle
                aire = ((rectangle.right - rectangle.left)
                        * (rectangle.bottom - rectangle.top))
                if aire < AIRE_MIN_PX or aire > aire_plafond:
                    continue
                identifiant = _identifiant_de(brut)
                if identifiant is None:
                    continue
                elements.append(Element(
                    identifiant,
                    rectangle.left, rectangle.top, rectangle.right, rectangle.bottom,
                    brut.CachedControlType))
            except Exception as erreur:
                echecs += 1
                dernier_echec = erreur     # un élément disparu en cours de route

        # Tout rejeter en silence masquerait une erreur de principe — c'est
        # ainsi qu'un oubli de propriété en cache est passé inaperçu. Mais
        # depuis qu'on reconstruit au déplacement, le cas « le curseur survole
        # une fenêtre sans rien de cliquable » se présente plusieurs fois par
        # seconde : le dire chaque fois noierait le journal. On n'avertit donc
        # que s'il y avait quelque chose à retenir, et de loin en loin.
        maintenant = time.perf_counter()
        if (not elements and trouves.Length
                and maintenant - self._dernier_cri > DELAI_ENTRE_PLAINTES_S):
            self._dernier_cri = maintenant
            self._journaliser(
                f'{JOURNAL_PREFIXE} rien retenu : {trouves.Length} elements bruts, '
                f'{echecs} illisibles (dernier motif : {dernier_echec}), '
                f'plafond d aire {int(aire_plafond)} px2')

        elements = _sans_les_conteneurs(elements)

        duree = (time.perf_counter() - depart) * 1000
        with self._verrou:
            self._elements = elements
            self._fenetre = hwnd
            self._derniere_duree_ms = duree
            self._dernier_calcul = time.perf_counter()


class Presseur:
    """Vérifie puis actionne, dans le fil qui exécute les commandes.

    Séparé de l'Aimant parce qu'il vit dans un autre fil et doit donc avoir sa
    propre instance d'UIA.
    """

    def __init__(self, journaliser=None):
        self._uia = None
        self._motif_refus = ''
        self._journaliser = journaliser or (lambda message: None)

    @property
    def motif_refus(self):
        """Pourquoi le dernier appui n'a pas abouti. Pour le journal, non pour
        l'utilisateur : lui verra simplement un clic ordinaire."""
        return self._motif_refus

    def _assurer(self):
        if self._uia is None:
            self._uia = _creer_uia()
        return self._uia

    def choisir(self, aimant, x, y):
        """Ce qu'un clic à ce point doit viser.

        L'aimant corrige une imprécision ; il ne contredit pas une intention.
        Si le curseur repose déjà sur quelque chose d'actionnable, l'utilisateur
        a dit ce qu'il voulait, et le bouton voisin — fût-il plus proche du
        centre — n'a pas à prendre sa place. L'aimant ne sert qu'au-dessus du
        vide.

        Cette même décision sert au cadre et à l'appui. Ils la prenaient
        chacun de leur côté, et divergeaient : le cadre se posait sur un
        élément pendant que le clic en visait un autre.
        """
        try:
            uia = self._assurer()
            vivant = uia.ElementFromPoint(wintypes.POINT(int(x), int(y)))
        except Exception:
            vivant = None

        if vivant is not None:
            ascendants, sans_aimant = [], False
            courant = vivant
            for rang in range(4):
                if courant is None:
                    break
                identifiant = _identifiant_de(courant)
                if identifiant is not None:
                    ascendants.append(identifiant)
                if (not sans_aimant and rang < PROFONDEUR_CIBLE_DIRECTE
                        and self._refuse_l_aimant(courant)):
                    sans_aimant = True
                try:
                    courant = uia.ControlViewWalker.GetParentElement(courant)
                except Exception:
                    break

            sous_le_curseur = aimant.element_connu(set(ascendants))
            if sous_le_curseur is not None:
                return sous_le_curseur      # une cible connue : on la presse

            if sans_aimant:
                # Le curseur repose dans un champ de saisie, une liste
                # déroulante, un curseur de réglage : des choses sur lesquelles
                # on clique sans que l'aimant ait à s'en mêler. On clique donc
                # là, et nulle part ailleurs.
                return None

        return aimant.plus_proche(x, y)

    def _refuse_l_aimant(self, element):
        """Le curseur repose-t-il sur une chose que l'aimant ne doit pas quitter ?

        Deux versions ont échoué avant celle-ci, et pour des raisons opposées.

        La première demandait « presser ceci aurait-il un effet ». Beaucoup trop
        large : en remontant quatre parents depuis un point perdu dans le vide,
        on finit presque toujours par trouver un ancêtre porteur d'un motif
        d'invocation. Le clic ordinaire l'emportait donc à peu près toujours,
        et l'aimant ne servait plus à rien.

        La seconde ajoutait la compacité, ce qui ne suffisait pas : un lien
        étroit autour d'un titre satisfait les deux conditions.

        La question juste est plus étroite. Depuis que la liste recense tout ce
        qui s'actionne, un bouton sous le curseur s'y trouve déjà : c'est
        element_connu qui le rend, et l'aimant n'a pas à se taire pour lui.
        Ne restent que les choses volontairement tenues hors de la liste — un
        champ de saisie, une liste déroulante, un curseur de réglage. Celles-là,
        et elles seules, méritent qu'on clique sans rien déplacer.
        """
        try:
            if element.CurrentControlType not in TYPES_SANS_AIMANT:
                return False
        except Exception:
            return False

        try:
            boite = element.CurrentBoundingRectangle
            aire = max(0, boite.right - boite.left) * max(0, boite.bottom - boite.top)
        except Exception:
            return False
        if aire <= 0:
            return False

        reference = self._aire_de_reference()
        return reference <= 0 or aire <= reference * PART_MAX_CIBLE_DIRECTE

    def _aire_de_reference(self):
        """L'aire de l'écran, pour juger si un élément est compact."""
        try:
            ecran = ctypes.windll.user32
            return max(0, ecran.GetSystemMetrics(0)) * max(0, ecran.GetSystemMetrics(1))
        except Exception:
            return 0

    def presser(self, cible):
        """Actionne l'élément visé par un vrai clic en son centre.

        On passait d'abord par l'invocation de l'accessibilité, et c'était la
        source de l'inconstance que l'on reprochait à l'aimant. Deux façons d'y
        échouer, toutes deux silencieuses :

        — l'invocation réussissait sur un conteneur sans rien déclencher ;
        — l'identité de l'élément avait changé depuis l'instantané, la
          vérification refusait, et l'aimant se repliait sur un clic ordinaire
          — c'est-à-dire, puisqu'on visait le vide, sur rien du tout.

        Un clic au centre de la cible est exactement ce que l'utilisateur
        ferait de sa main. Il emporte toute la sémantique de la page, ne
        dépend d'aucune identité, et presse ce que le cadre montrait — ce
        qu'on lui avait promis.
        """
        return self._cliquer_au_centre(cible)

    def _cliquer_au_centre(self, cible):
        """Clique au milieu de la cible, puis rend le curseur à sa place."""
        try:
            import pyautogui
        except Exception as erreur:
            self._motif_refus = f'clic impossible : {erreur}'
            return False
        depart = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(depart))
        x, y = cible.centre
        try:
            pyautogui.click(int(x), int(y))
        except Exception as erreur:
            self._motif_refus = f'clic refusé : {erreur}'
            return False
        finally:
            user32.SetCursorPos(depart.x, depart.y)
        return True


# --- Essai en ligne de commande -----------------------------------------

if __name__ == '__main__':
    preparer_dpi()
    print("Placez le curseur où vous voulez. Sondage pendant 10 secondes.\n")
    aimant = Aimant(journaliser=print)
    aimant.invalider()
    time.sleep(1.0)
    for tour in range(10):
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        aimant.invalider()
        time.sleep(0.6)
        cible = aimant.plus_proche(point.x, point.y)
        etat = aimant.etat()
        if cible:
            distance = cible.distance(point.x, point.y)
            print(f'  {etat["elements"]:4d} elements en {etat["duree_ms"]:5.1f} ms | '
                  f'curseur ({point.x},{point.y}) -> {cible!r} a {distance:.0f} px')
        else:
            print(f'  {etat["elements"]:4d} elements en {etat["duree_ms"]:5.1f} ms | '
                  f'curseur ({point.x},{point.y}) -> rien dans le rayon')
        time.sleep(0.4)
    aimant.arreter()
