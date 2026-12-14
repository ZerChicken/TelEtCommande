"""Mesure l'âge d'une commande sans faire confiance à l'horloge d'en face.

La page estampille ses messages avec `Date.now()`, l'agent les juge avec
`time.time()` : deux horloges murales indépendantes. Les comparer directement,
avec cinq secondes de marge, c'est accepter qu'un téléphone dont la montre
dérive — et un téléphone qui sort de vingt minutes de veille se resynchronise
volontiers d'un coup — voie **toutes** ses commandes refusées en silence.

On ne mesure donc pas une date, mais un écart. Le plus petit décalage observé
sur la session est la meilleure estimation du décalage pur entre les deux
horloges : c'est celui du message qui a le moins traîné en route. Tout âge se
compte ensuite par rapport à lui, si bien qu'un décalage constant, fût-il de
plusieurs heures, devient inoffensif, et que seul un vrai retard est rejeté.
"""

import time


class EcartHorloge:
    """Suit le décalage avec l'horloge d'un correspondant, sur la durée d'une session."""

    __slots__ = ('_decalage',)

    def __init__(self):
        self._decalage = None

    def reinitialiser(self):
        self._decalage = None

    def age(self, horodatage):
        """Âge en secondes, corrigé du décalage d'horloge. None si non datable."""
        if not isinstance(horodatage, (int, float)) or isinstance(horodatage, bool):
            return None
        emission = horodatage / 1000.0 if horodatage > 10 ** 11 else float(horodatage)
        brut = time.time() - emission
        # Le plus petit écart jamais vu fait référence : c'est le message le moins retardé.
        if self._decalage is None or brut < self._decalage:
            self._decalage = brut
        return brut - self._decalage

    def perimee(self, horodatage, limite_s):
        age = self.age(horodatage)
        return age is not None and age > limite_s
