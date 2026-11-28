"""Les dépendances injectées dans les routes avec Depends."""

import os
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.security import OAuth2PasswordBearer

from gopay.change import ClientChange
from gopay.errors import AccesRefuse, NonAuthentifie, ServiceIndisponible
from gopay.fraude.client import ClientFraude
from gopay.idempotence import StockIdempotence
from gopay.jobs import StockJobs
from gopay.ml import ModeleFraude
from gopay.models import Utilisateur, Wallet
from gopay.repository import MemoireRepository
from gopay.securite import creer_comptes_demo, decoder
from gopay.services import AntiFraude, GoPayService
from gopay.webhooks import EnvoyeurWebhooks

_repo = MemoireRepository(latence=0.005)  # 5 ms, comme une vraie base de données
_idempotence = StockIdempotence()
_change = ClientChange(os.environ.get("GOPAY_CHANGE_URL", "http://127.0.0.1:8001"))
_antifraude = ClientFraude(os.environ.get("GOPAY_FRAUDE_ADRESSE", "localhost:50051"))
_envoyeur = EnvoyeurWebhooks()
_jobs = StockJobs()  # TD5

if os.environ.get("GOPAY_MDP_DEMO"):  # TD4 : comptes de démonstration, seulement si la variable existe
    creer_comptes_demo(_repo, os.environ["GOPAY_MDP_DEMO"])


def get_repository() -> MemoireRepository:
    """Le stockage partagé par toute l'application."""
    return _repo


def get_antifraude() -> AntiFraude:
    """Le client FraudCheck ; remplacé par un faux dans les tests."""
    return _antifraude


def get_service(
    repo: Annotated[MemoireRepository, Depends(get_repository)],
    antifraude: Annotated[AntiFraude, Depends(get_antifraude)],
) -> GoPayService:
    """Le service métier, construit à chaque requête avec ses dépendances."""
    return GoPayService(repo, antifraude)


def get_idempotence() -> StockIdempotence:
    """Le stock des Idempotency-Key déjà traitées."""
    return _idempotence


def get_change() -> ClientChange:
    """Le client du service de change ; remplacé par un faux dans les tests."""
    return _change


Service = Annotated[GoPayService, Depends(get_service)]
Idempotence = Annotated[StockIdempotence, Depends(get_idempotence)]
Change = Annotated[ClientChange, Depends(get_change)]
CleIdempotence = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)]


# ---------- TD4 : authentification et autorisation ----------
# auto_error=False : sans en-tête, on lève nous-mêmes NonAuthentifie, au format Problem Details.
schema_oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/token", auto_error=False)


def jeton_courant(
    repo: Annotated[MemoireRepository, Depends(get_repository)],
    jeton: Annotated[str | None, Depends(schema_oauth2)],
) -> tuple[Utilisateur, dict[str, Any]]:
    """Lit l'en-tête Authorization: Bearer et vérifie l'access token."""
    if jeton is None:
        raise NonAuthentifie("Jeton manquant : en-tête Authorization: Bearer <jeton> attendu.")
    return decoder(repo, jeton, "access")


def utilisateur_courant(
    jeton: Annotated[tuple[Utilisateur, dict[str, Any]], Depends(jeton_courant)],
) -> Utilisateur:
    """Le compte connecté (remplacé par un admin de test dans les tests des TD1 à TD3)."""
    return jeton[0]


def exiger_role(*roles: str) -> Callable[[Utilisateur], Utilisateur]:
    """Fabrique une dépendance qui n'accepte que les rôles donnés (sinon 403)."""

    def verifier(utilisateur: Annotated[Utilisateur, Depends(utilisateur_courant)]) -> Utilisateur:
        if utilisateur.role not in roles:
            raise AccesRefuse(f"Cette opération est réservée aux rôles : {', '.join(roles)}.")
        return utilisateur

    return verifier


JetonCourant = Annotated[tuple[Utilisateur, dict[str, Any]], Depends(jeton_courant)]
AgentOuAdmin = Annotated[Utilisateur, Depends(exiger_role("agent", "admin"))]
AnalysteOuAdmin = Annotated[Utilisateur, Depends(exiger_role("analyste", "admin"))]
Admin = Annotated[Utilisateur, Depends(exiger_role("admin"))]


def wallet_courant(service: Service, utilisateur: AgentOuAdmin, x_wallet_id: Annotated[int, Header()]) -> Wallet:
    """Le wallet du client servi au guichet, lu dans l'en-tête X-Wallet-Id.

    TD4 : il doit appartenir à l'agent connecté (sinon 404), comme pour GET /v1/wallets/{id}.
    """
    return service.lire_wallet_pour(utilisateur, x_wallet_id)


WalletCourant = Annotated[Wallet, Depends(wallet_courant)]


def get_envoyeur() -> EnvoyeurWebhooks:
    """L'envoyeur de webhooks ; remplacé par un faux dans les tests."""
    return _envoyeur


Envoyeur = Annotated[EnvoyeurWebhooks, Depends(get_envoyeur)]


# ---------- TD5 : le modèle et les jobs ----------
def get_modele(request: Request) -> ModeleFraude:
    """Le modèle chargé par lifespan. S'il manque, les routes de prédiction répondent 503."""
    modele: ModeleFraude | None = getattr(request.app.state, "modele", None)
    if modele is None:
        raise ServiceIndisponible("Le modèle de fraude n'est pas chargé : lancez entrainer.py, puis redémarrez l'API.")
    return modele


Modele = Annotated[ModeleFraude, Depends(get_modele)]


def get_jobs() -> StockJobs:
    """Le stock des traitements par lots ; remplacé par un stock neuf dans les tests."""
    return _jobs


Jobs = Annotated[StockJobs, Depends(get_jobs)]
