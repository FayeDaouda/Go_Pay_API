"""Le stockage des données. Aujourd'hui en mémoire ; demain PostgreSQL."""

import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import date
from decimal import Decimal

from gopay.models import Transaction, Transfert, Utilisateur, Wallet


class MemoireRepository:
    """Stockage en mémoire, avec une latence simulée et un verrou par wallet."""

    def __init__(self, latence: float = 0.0) -> None:
        self.wallets: dict[int, Wallet] = {}
        self.transferts: dict[int, Transfert] = {}
        self.transactions: dict[int, Transaction] = {}
        self.webhooks: dict[int, tuple[str, str]] = {}  # marchand_id → (url, secret)
        self._compteurs = {"wallet": 0, "transfert": 0, "transaction": 0, "utilisateur": 0}
        self._latence = latence  # simule le temps de réponse d'une vraie base de données
        self._verrous: dict[int, threading.Lock] = {}
        self._verrou_global = threading.Lock()
        # TD4 : comptes et jetons
        self.utilisateurs: dict[str, Utilisateur] = {}  # login → utilisateur
        self.refresh_actifs: dict[str, str] = {}  # jti d'un refresh token encore utilisable → login
        self.refresh_utilises: dict[str, str] = {}  # jti d'un refresh token déjà échangé → login
        self.access_revoques: dict[str, int] = {}  # jti d'un access token révoqué → son exp

    def _prochain_id(self, nom: str) -> int:
        """Donne le prochain identifiant, sans doublon même entre threads."""
        with self._verrou_global:
            self._compteurs[nom] += 1
            return self._compteurs[nom]

    # ----- Verrous (R10) -----
    @contextmanager
    def verrous(self, *wallet_ids: int) -> Iterator[None]:
        """Verrouille un ou plusieurs wallets, toujours dans le même ordre pour éviter l'interblocage."""
        with ExitStack() as pile:
            for wallet_id in sorted(set(wallet_ids)):
                with self._verrou_global:
                    verrou = self._verrous.setdefault(wallet_id, threading.Lock())
                pile.enter_context(verrou)
            yield

    def lire_solde(self, wallet: Wallet) -> Decimal:
        """Lit le solde comme le ferait une base de données : la réponse arrive quelques ms plus tard."""
        solde = wallet.solde
        time.sleep(self._latence)
        return solde

    # ----- Wallets -----
    def creer_wallet(
        self, nom: str, telephone: str, type_: str, region: str = "Dakar", agent_id: int | None = None
    ) -> Wallet:
        """Enregistre un nouveau wallet, rattaché à l'agent qui l'ouvre (TD4)."""
        wallet = Wallet(
            id=self._prochain_id("wallet"), nom=nom, telephone=telephone, type=type_, region=region, agent_id=agent_id
        )
        self.wallets[wallet.id] = wallet
        return wallet

    # ----- Utilisateurs (TD4) -----
    def creer_utilisateur(self, login: str, empreinte: str, role: str) -> Utilisateur:
        """Enregistre un compte ; on ne reçoit que l'empreinte du mot de passe."""
        utilisateur = Utilisateur(id=self._prochain_id("utilisateur"), login=login, empreinte=empreinte, role=role)
        self.utilisateurs[login] = utilisateur
        return utilisateur

    def utilisateur(self, login: str) -> Utilisateur | None:
        """Le compte de ce login, ou None."""
        return self.utilisateurs.get(login)

    def wallet(self, wallet_id: int) -> Wallet | None:
        """Le wallet de cet identifiant, ou None."""
        return self.wallets.get(wallet_id)

    def wallets_de(self, agent_id: int) -> list[Wallet]:
        """Tous les wallets rattachés à cet agent, du plus ancien au plus récent."""
        return [w for w in self.wallets.values() if w.agent_id == agent_id]

    def wallet_de(self, agent_id: int, wallet_id: int) -> Wallet | None:
        """Le wallet wallet_id, seulement s'il est rattaché à cet agent (TD4, correction BOLA)."""
        wallet = self.wallets.get(wallet_id)
        if wallet is None or wallet.agent_id != agent_id:
            return None
        return wallet

    def wallet_par_telephone(self, telephone: str) -> Wallet | None:
        """Le wallet de ce numéro, ou None."""
        for wallet in self.wallets.values():
            if wallet.telephone == telephone:
                return wallet
        return None

    # ----- Transferts -----
    def creer_transfert(
        self, expediteur_id: int, beneficiaire_tel: str, montant: Decimal, frais: Decimal, code: str
    ) -> Transfert:
        """Enregistre un nouveau transfert en attente de retrait."""
        transfert = Transfert(
            id=self._prochain_id("transfert"),
            expediteur_id=expediteur_id,
            beneficiaire_tel=beneficiaire_tel,
            montant=montant,
            frais=frais,
            code_retrait=code,
        )
        self.transferts[transfert.id] = transfert
        return transfert

    def transfert_par_code(self, code: str) -> Transfert | None:
        """Le transfert de ce code de retrait, ou None."""
        for transfert in self.transferts.values():
            if transfert.code_retrait == code:
                return transfert
        return None

    # ----- Transactions -----
    def ajouter_transaction(
        self, wallet: Wallet, type_: str, montant: Decimal, frais: Decimal, reference: str | None = None
    ) -> Transaction:
        """Ajoute une ligne à l'historique, avec le solde après opération."""
        transaction = Transaction(
            id=self._prochain_id("transaction"),
            wallet_id=wallet.id,
            type=type_,
            montant=montant,
            frais=frais,
            solde_apres=wallet.solde,
            reference=reference,
        )
        self.transactions[transaction.id] = transaction
        return transaction

    def transactions_du_wallet(
        self,
        wallet_id: int,
        avant: int | None,
        limite: int,
        type_: str | None = None,
        du: date | None = None,
        au: date | None = None,
    ) -> list[Transaction]:
        """Les transactions du wallet, de la plus récente à la plus ancienne, filtrées."""
        resultat = []
        for t in sorted(self.transactions.values(), key=lambda t: t.id, reverse=True):
            jour = t.cree_le.date()
            if t.wallet_id != wallet_id:
                continue
            if avant is not None and t.id >= avant:
                continue
            if type_ is not None and t.type != type_:
                continue
            if du is not None and jour < du:
                continue
            if au is not None and jour > au:
                continue
            resultat.append(t)
        return resultat[:limite]
