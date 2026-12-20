"""Canal WebRTC de TelEtCommande, côté machine pilotée.

Le Pi ne sert qu'aux présentations : l'agent y attend une offre, y dépose sa
réponse, puis parle en direct avec le téléphone. Comme il patiente déjà quand
le téléphone revient, sa première offre ne coûte qu'un aller simple — c'est ce
qui rend le retour instantané après un long sommeil.

Deux canaux arrivent du navigateur :
  — « commandes » : ordonné et fiable, avec accusé de réception.
  — « pointeur »  : ni ordonné ni retransmis. Un déplacement périmé est perdu
    plutôt que renvoyé, et ne bloque jamais les suivants.

Convention des messages, désormais sans ambiguïté :
  `t`   = le type de message ('press', 'move', 'type', 'url', 'ping')
  `ts`  = l'horodatage d'émission, en millisecondes, jugé par `EcartHorloge`
          (un décalage d'horloge entre les deux appareils reste sans effet)
  `seq` = numéro d'ordre dans la session : un numéro déjà exécuté est ignoré,
          si bien qu'un renvoi après une coupure ne met jamais deux fois « pause ».
"""

import asyncio
import json
import logging

import aiohttp
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.sdp import candidate_from_sdp

from horloge import EcartHorloge

JOURNAL = logging.getLogger("telecommande.webrtc")

AGE_MAX_S = 5.0            # au-delà, une commande est périmée : elle ne se rejoue pas
ATTENTE_MIN_S = 1.0        # repli après une erreur réseau
ATTENTE_MAX_S = 15.0
# Passé ce délai, une offre n'attend plus personne : la page a renoncé.
OFFRE_PERIMEE_S = 20


class CanalWebRTC:
    """Attend des offres auprès du Pi et tient un pair WebRTC à la fois."""

    def __init__(self, base_pi: str, jeton: str, executer_action, deplacer_pointeur):
        self.url = base_pi.rstrip("/") + "/telecommande/php/agent.php"
        self.jeton = jeton
        self.executer_action = executer_action      # (type, charge) -> bool
        self.deplacer_pointeur = deplacer_pointeur  # (dx, dy) -> None
        self.curseur = 0
        self._boite_vidangee = False
        self.pc = None
        self.negociation = None
        self.horloge = EcartHorloge()
        self.dernier_seq = 0

    # ------------------------------------------------------------------
    # Boucle d'attente
    # ------------------------------------------------------------------
    async def tourner(self):
        attente = ATTENTE_MIN_S
        async with aiohttp.ClientSession() as session:
            while True:
                try:
                    signaux = await self._attendre(session)
                    attente = ATTENTE_MIN_S
                    for signal in self._ecarter_les_perimees(signaux):
                        await self._traiter(session, signal)
                except asyncio.CancelledError:
                    raise
                except Exception as erreur:
                    # Pi injoignable, Tailscale endormi, site redémarré : on repart,
                    # sans jamais cesser d'attendre. L'agent doit être là au retour.
                    JOURNAL.warning("Signalisation indisponible (%s) ; nouvel essai dans %.0f s", erreur, attente)
                    await asyncio.sleep(attente)
                    attente = min(attente * 2, ATTENTE_MAX_S)

    async def _attendre(self, session):
        # Au tout premier passage on se place à la fin de la boîte : ce qui s'y
        # trouve date d'avant notre démarrage et n'attend plus personne.
        if self.curseur == 0 and not self._boite_vidangee:
            self._boite_vidangee = True
            params = {"action": "attendre", "jeton": self.jeton, "depuis": "0"}
            try:
                async with session.get(self.url, params=params,
                                       timeout=aiohttp.ClientTimeout(total=60)) as reponse:
                    reponse.raise_for_status()
                    vieux = (await reponse.json(content_type=None)).get("signaux") or []
                for signal in vieux:
                    self.curseur = max(self.curseur, int(signal["id"]))
                if vieux:
                    JOURNAL.info("%d signaux d'avant le démarrage écartés", len(vieux))
            except Exception:
                pass      # boîte illisible : on repart normalement

        params = {"action": "attendre", "jeton": self.jeton, "depuis": str(self.curseur)}
        async with session.get(self.url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as reponse:
            if reponse.status == 403:
                raise RuntimeError("jeton refusé — rejumelez le PC depuis le menu ☰ du site")
            reponse.raise_for_status()
            donnees = await reponse.json(content_type=None)
        signaux = donnees.get("signaux") or []
        for signal in signaux:
            self.curseur = max(self.curseur, int(signal["id"]))
        return signaux

    def _ecarter_les_perimees(self, signaux):
        """Ne garde que la dernière offre, et jette celles qui ont vieilli.

        Chaque offre referme la liaison en cours, puisqu'on n'en tient qu'une.
        Rejouer une file d'offres revenait donc à se saborder autant de fois
        qu'elle comptait d'entrées — ce que faisait l'agent à chaque
        redémarrage, en reprenant la boîte depuis le début. Le journal le
        montrait sans équivoque : des négociations vieilles de dix minutes
        ressurgissaient, chacune tuant la précédente.

        Une offre dépassée ne vaut rien : la page qui l'a déposée a cessé de
        l'attendre depuis longtemps. On se fie à l'horloge du Pi, la même pour
        tous les signaux, plutôt qu'à la nôtre, qui n'a pas à s'accorder.
        """
        if len(signaux) < 2:
            return signaux
        dates = [int(x["cree"]) for x in signaux if x.get("cree") is not None]
        recent = max(dates) if dates else None

        retenus, derniere_offre = [], None
        for signal in signaux:
            if signal.get("genre") != "offre":
                retenus.append(signal)
                continue
            cree = signal.get("cree")
            if recent is not None and cree is not None and recent - int(cree) > OFFRE_PERIMEE_S:
                continue                      # vieille de plusieurs minutes
            derniere_offre = signal           # seule la dernière compte
        if derniere_offre is not None:
            retenus.append(derniere_offre)
            JOURNAL.info("%d signaux reçus, une seule offre retenue", len(signaux))
        retenus.sort(key=lambda x: int(x["id"]))
        return retenus

    async def _deposer(self, session, genre, charge):
        corps = {
            "action": "repondre",
            "jeton": self.jeton,
            "negociation": self.negociation,
            "genre": genre,
            "charge": charge,
        }
        async with session.post(self.url, json=corps, timeout=aiohttp.ClientTimeout(total=15)) as reponse:
            reponse.raise_for_status()

    # ------------------------------------------------------------------
    # Négociation
    # ------------------------------------------------------------------
    async def _traiter(self, session, signal):
        genre = signal.get("genre")
        charge = signal.get("charge")
        if isinstance(charge, str):
            try:
                charge = json.loads(charge)
            except ValueError:
                return
        if not isinstance(charge, dict):
            return

        if genre == "offre":
            await self._repondre_a_l_offre(session, signal.get("negociation"), charge)
        elif genre == "candidat" and self.pc is not None and signal.get("negociation") == self.negociation:
            try:
                candidat = candidate_from_sdp(charge["candidate"].split(":", 1)[1])
                candidat.sdpMid = charge.get("sdpMid")
                candidat.sdpMLineIndex = charge.get("sdpMLineIndex")
                await self.pc.addIceCandidate(candidat)
            except Exception:
                pass   # un candidat illisible n'emporte pas la session
        elif genre == "fin":
            await self._fermer()

    async def _repondre_a_l_offre(self, session, negociation, offre):
        await self._fermer()
        self.negociation = negociation
        # Nouvelle session : on réapprend le décalage d'horloge et on repart de zéro
        # pour les numéros d'ordre, que la page recommence elle aussi à 1.
        self.horloge.reinitialiser()
        self.dernier_seq = 0

        # Le tailnet ne sert qu'aux présentations : les données passent par le
        # réseau local quand les deux appareils y sont, et c'est le cas courant.
        # Ailleurs, STUN donne à chacun son adresse publique, ce qui permet de
        # percer les deux NAT sans que le téléphone ait à rejoindre le tailnet.
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[
            RTCIceServer(urls="stun:stun.l.google.com:19302"),
            RTCIceServer(urls="stun:stun1.l.google.com:19302"),
        ]))
        self.pc = pc

        @pc.on("datachannel")
        def _canal(canal):
            self._brancher(canal)

        @pc.on("connectionstatechange")
        async def _etat():
            JOURNAL.info("Liaison directe : %s", pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                if self.pc is pc:
                    await self._fermer()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=offre["sdp"], type=offre["type"]))
        reponse = await pc.createAnswer()
        # aiortc attend la fin du ramassage ICE : la description locale porte déjà
        # tous les candidats, il n'y a donc rien à distiller ensuite.
        await pc.setLocalDescription(reponse)

        await self._deposer(session, "reponse", {
            "type": pc.localDescription.type,
            "sdp": pc.localDescription.sdp,
        })
        JOURNAL.info("Réponse déposée pour la négociation %s", negociation)

    def _brancher(self, canal):
        nom = canal.label

        @canal.on("message")
        def _message(brut):
            try:
                msg = json.loads(brut)
            except (ValueError, TypeError):
                return

            if self.horloge.perimee(msg.get("ts"), AGE_MAX_S):
                return   # trop longtemps en route : la commande ne vaut plus rien

            type_msg = msg.get("t")

            if type_msg == "move":
                self.deplacer_pointeur(int(msg.get("dx", 0)), int(msg.get("dy", 0)))
                return

            if type_msg == "ping":
                self._accuser(canal, msg.get("id"), "pong")
                return

            # Numéro d'ordre : le canal est ordonné, un simple plus-haut-vu suffit.
            # C'est ce qui rend un renvoi sans danger après une coupure.
            seq = msg.get("seq")
            if isinstance(seq, int) and not isinstance(seq, bool):
                if seq <= self.dernier_seq:
                    self._accuser(canal, msg.get("id"), "ok")   # déjà faite : on le confirme sans refaire
                    return
                self.dernier_seq = seq

            charge = None
            if type_msg == "press":
                charge = msg.get("a")
            elif type_msg == "type":
                charge = msg.get("text")
            elif type_msg == "url":
                charge = msg.get("url")
            else:
                return

            ok = self.executer_action(type_msg, charge)
            self._accuser(canal, msg.get("id"), "ok" if ok else "ko")

        JOURNAL.info("Canal « %s » ouvert", nom)

    @staticmethod
    def _accuser(canal, identifiant, verdict):
        if identifiant is None or canal.readyState != "open":
            return
        try:
            canal.send(json.dumps({"id": identifiant, "t": verdict}))
        except Exception:
            pass

    async def _fermer(self):
        pc, self.pc = self.pc, None
        if pc is not None:
            try:
                await pc.close()
            except Exception:
                pass
