"""Les règles métier de Go Pay (R1 à R15). Aucun code HTTP ici."""

import secrets
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

from gopay.change import ClientChange
from gopay.errors import (
    CodeDejaUtilise,
    OperationInterdite,
    RessourceIntrouvable,
    ServiceIndisponible,
    SoldeInsuffisant,
    TelephoneDejaUtilise,
)
from gopay.fraude.client import Verdict
from gopay.models import Transaction, Transfert, Utilisateur, Wallet
from gopay.repository import MemoireRepository

TAUX_FRAIS = Decimal("0.01")  # R2 : 1 %
FRAIS_MINIMUM = Decimal("50")  # R2 : 50 FCFA minimum
MONTANT_MINIMUM = Decimal("100")  # R1
UN_FRANC = Decimal("1")
ARRONDI = ROUND_HALF_UP  # R8 : au franc le plus proche, une moitié vers le haut
SEUIL_SANS_ANTIFRAUDE = Decimal("50000")  # R13


class AntiFraude(Protocol):
    """Tout objet qui sait évaluer un transfert : le vrai client gRPC, ou un faux en test."""

    def evaluer(self, wallet_id: int, montant: int, beneficiaire_tel: str, region: str) -> Verdict: ...


def arrondir_au_franc(montant: Decimal) -> Decimal:
    """R8 : 50,50 donne 51 ; 50,49 donne 50."""
    return montant.quantize(UN_FRANC, rounding=ARRONDI)


def calculer_frais(montant: Decimal) -> Decimal:
    """R2 : 1 % du montant, arrondi au franc (R8), avec un minimum de 50 FCFA."""
    return max(arrondir_au_franc(montant * TAUX_FRAIS), FRAIS_MINIMUM)


class GoPayService:
    """Applique les règles métier ; ne connaît ni HTTP ni la base de données."""

    def __init__(self, repo: MemoireRepository, antifraude: AntiFraude | None = None) -> None:
        self.repo = repo
        self.antifraude = antifraude

    # ----- Wallets -----
    def ouvrir_wallet(
        self, nom: str, telephone: str, type_: str, region: str = "Dakar", agent_id: int | None = None
    ) -> Wallet:
        """Ouvre un wallet, un seul par numéro de téléphone, rattaché à l'agent qui l'ouvre."""
        if self.repo.wallet_par_telephone(telephone) is not None:
            raise TelephoneDejaUtilise(f"Le numéro {telephone} a déjà un wallet.")
        return self.repo.creer_wallet(nom, telephone, type_, region, agent_id)

    def lire_wallet(self, wallet_id: int) -> Wallet:
        """Le wallet demandé, ou une erreur 404."""
        wallet = self.repo.wallet(wallet_id)
        if wallet is None:
            raise RessourceIntrouvable(f"Aucun wallet avec l'identifiant {wallet_id}.")
        return wallet

    def wallets_pour(self, utilisateur: Utilisateur) -> list[Wallet]:
        """La liste des wallets visibles : tous pour un admin, seulement les siens pour un agent (BOLA)."""
        if utilisateur.role == "admin":
            return list(self.repo.wallets.values())
        return self.repo.wallets_de(utilisateur.id)

    def lire_wallet_pour(self, utilisateur: Utilisateur, wallet_id: int) -> Wallet:
        """TD4 : un admin lit tout ; un agent ne lit que ses wallets. Sinon 404, comme un wallet inexistant."""
        if utilisateur.role == "admin":
            return self.lire_wallet(wallet_id)
        wallet = self.repo.wallet_de(utilisateur.id, wallet_id)
        if wallet is None:
            raise RessourceIntrouvable(f"Aucun wallet avec l'identifiant {wallet_id}.")
        return wallet

    def deposer(self, wallet_id: int, montant: Decimal) -> Transaction:
        """Crédite le wallet, sous verrou (R10)."""
        wallet = self.lire_wallet(wallet_id)
        with self.repo.verrous(wallet.id):  # R10
            wallet.solde = self.repo.lire_solde(wallet) + montant
            return self.repo.ajouter_transaction(wallet, "depot", montant, Decimal("0"))

    # ----- Transferts (R1 à R5, R10, R12, R13) -----
    def transferer(self, expediteur: Wallet, beneficiaire_tel: str, montant: Decimal) -> Transfert:
        """Contrôle anti-fraude, puis débit du montant et des frais sous verrou."""
        frais = calculer_frais(montant)  # R2
        total = montant + frais  # R3
        self._controler_fraude(expediteur, beneficiaire_tel, montant)  # R12, R13 : avant tout débit, hors verrou
        with self.repo.verrous(expediteur.id):  # R10 : un seul transfert à la fois par wallet
            solde = self.repo.lire_solde(expediteur)
            if solde < total:  # R4
                raise SoldeInsuffisant(
                    f"Solde de {solde} FCFA ; montant + frais : {total} FCFA.", solde=solde, requis=total
                )
            expediteur.solde = solde - total  # R3
            code = self._nouveau_code()  # R5
            transfert = self.repo.creer_transfert(expediteur.id, beneficiaire_tel, montant, frais, code)
            self.repo.ajouter_transaction(
                expediteur, "transfert", montant, frais, reference=f"transfert:{transfert.id}"
            )
            return transfert

    def _controler_fraude(self, expediteur: Wallet, beneficiaire_tel: str, montant: Decimal) -> None:
        """R12 : bloquer si FraudCheck le demande ; R13 : que faire s'il ne répond pas."""
        if self.antifraude is None:
            return
        try:
            verdict = self.antifraude.evaluer(expediteur.id, int(montant), beneficiaire_tel, expediteur.region)
        except ServiceIndisponible:
            if montant >= SEUIL_SANS_ANTIFRAUDE:  # R13 : trop risqué sans avis
                raise
            return  # R13 : petit montant, on laisse passer
        if verdict.bloquer:  # R12
            raise OperationInterdite(
                f"Transfert bloqué par l'anti-fraude (score {verdict.score:.2f} : {verdict.raison})."
            )

    def _nouveau_code(self) -> str:
        """R5 : un code à 6 chiffres, tiré au hasard de façon sûre, jamais en double."""
        while True:
            code = f"{secrets.randbelow(1_000_000):06d}"
            if self.repo.transfert_par_code(code) is None:
                return code

    # ----- Transferts de la diaspora (R11) -----
    def transferer_depuis_diaspora(
        self, expediteur: Wallet, beneficiaire_tel: str, devise: str, montant_devise: Decimal, change: ClientChange
    ) -> tuple[Transfert, Decimal]:
        """Le paiement en devise est encaissé par un partenaire : aucun wallet n'est débité."""
        taux = change.taux(devise)
        montant = arrondir_au_franc(montant_devise * taux)  # R8
        if montant < MONTANT_MINIMUM:  # R1
            raise OperationInterdite(f"{montant_devise} {devise} font {montant} FCFA, sous le minimum de 100 FCFA.")
        frais = calculer_frais(montant)  # R2
        transfert = self.repo.creer_transfert(expediteur.id, beneficiaire_tel, montant, frais, self._nouveau_code())
        self.repo.ajouter_transaction(
            expediteur, "transfert_diaspora", montant, frais, reference=f"transfert:{transfert.id}"
        )
        return transfert, taux

    def transfert_de(self, expediteur: Wallet, transfert_id: int) -> Transfert:
        """Un transfert de cet expéditeur ; 404 sinon, pour ne pas révéler le code d'un autre."""
        transfert = self.repo.transferts.get(transfert_id)
        if transfert is None or transfert.expediteur_id != expediteur.id:
            raise RessourceIntrouvable(f"Aucun transfert {transfert_id} pour ce wallet.")
        return transfert

    # ----- Retraits (R6) -----
    def retirer(self, code: str, beneficiaire_tel: str) -> Transfert:
        """Marque le transfert comme retiré, une seule fois (R6)."""
        transfert = self.repo.transfert_par_code(code)
        if transfert is None or transfert.beneficiaire_tel != beneficiaire_tel:
            raise RessourceIntrouvable("Code de retrait inconnu pour ce numéro.")
        with self.repo.verrous(transfert.expediteur_id):  # deux agents ne paient pas le même code
            if transfert.statut == "retire":  # R6
                raise CodeDejaUtilise("Ce code de retrait a déjà été utilisé.")
            transfert.statut = "retire"
        return transfert

    # ----- Paiements marchands (R7, R10) -----
    def payer(self, client: Wallet, marchand_id: int, montant: Decimal) -> Transaction:
        """Débite le client et crédite le marchand, les deux sous verrou (R7, R10)."""
        marchand = self.repo.wallet(marchand_id)
        if marchand is None or marchand.type != "marchand":
            raise RessourceIntrouvable(f"Aucun marchand affilié avec l'identifiant {marchand_id}.")
        if marchand.id == client.id:
            raise OperationInterdite("Un marchand ne peut pas se payer lui-même.")
        with self.repo.verrous(client.id, marchand.id):  # R10 : les deux wallets changent
            solde = self.repo.lire_solde(client)
            if solde < montant:
                raise SoldeInsuffisant(
                    f"Solde de {solde} FCFA ; montant : {montant} FCFA.", solde=solde, requis=montant
                )
            client.solde = solde - montant
            marchand.solde = self.repo.lire_solde(marchand) + montant
            self.repo.ajouter_transaction(
                marchand, "paiement_recu", montant, Decimal("0"), reference=f"client:{client.id}"
            )
            return self.repo.ajouter_transaction(
                client, "paiement_envoye", montant, Decimal("0"), reference=f"marchand:{marchand.id}"
            )

    # ----- Webhooks des marchands (R15) -----
    def configurer_webhook(self, marchand_id: int, url: str) -> str:
        """Enregistre l'adresse du marchand et lui remet un secret, affiché une seule fois."""
        marchand = self.lire_wallet(marchand_id)
        if marchand.type != "marchand":
            raise OperationInterdite("Seul un wallet marchand peut recevoir des webhooks.")
        secret = secrets.token_hex(32)
        self.repo.webhooks[marchand_id] = (url, secret)
        return secret

    # ----- Historique -----
    def historique(
        self,
        wallet_id: int,
        cursor: int | None,
        limit: int,
        type_: str | None = None,
        du: date | None = None,
        au: date | None = None,
    ) -> tuple[list[Transaction], int | None]:
        """Une page d'historique, avec les filtres facultatifs."""
        self.lire_wallet(wallet_id)
        if du is not None and au is not None and du > au:
            raise OperationInterdite("La date « du » doit précéder la date « au ».")
        items = self.repo.transactions_du_wallet(wallet_id, cursor, limit + 1, type_, du, au)
        if len(items) > limit:  # il reste au moins une page
            return items[:limit], items[limit - 1].id
        return items, None
