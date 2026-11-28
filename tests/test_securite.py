"""Tests du TD4 : de vrais jetons, sans remplacer l'authentification."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from gopay.dependencies import get_antifraude, get_idempotence, get_repository
from gopay.idempotence import StockIdempotence
from gopay.main import app
from gopay.repository import MemoireRepository
from gopay.securite import COMPTES_DEMO, hacher
from tests.test_api import TEL_AWA, TEL_MODOU, FauxAntiFraude

MDP = "mot-de-passe-de-test"
EMPREINTE = hacher(MDP)  # calculée une seule fois : Argon2 est lent exprès


@pytest.fixture
def repo() -> MemoireRepository:
    """Une base neuve avec les quatre comptes de démonstration."""
    repo = MemoireRepository()
    for login, role in COMPTES_DEMO.items():  # fatou admin, awa et moussa agents, ibrahima analyste
        repo.creer_utilisateur(login, EMPREINTE, role)
    return repo


@pytest.fixture
def client(repo: MemoireRepository) -> Iterator[TestClient]:
    """Un client de test qui passe par la vraie authentification."""
    idem = StockIdempotence()
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_idempotence] = lambda: idem
    app.dependency_overrides[get_antifraude] = lambda: FauxAntiFraude()
    yield TestClient(app)
    app.dependency_overrides.clear()


def connexion(client: TestClient, login: str, mdp: str = MDP) -> dict[str, str]:
    """Se connecte et renvoie la paire de jetons."""
    r = client.post("/auth/token", data={"username": login, "password": mdp})
    assert r.status_code == 200, r.text
    return dict(r.json())


def bearer(client: TestClient, login: str) -> dict[str, str]:
    """L'en-tête Authorization d'un compte connecté."""
    return {"Authorization": f"Bearer {connexion(client, login)['access_token']}"}


def ouvrir_wallet(client: TestClient, agent: str, telephone: str) -> int:
    """Un agent ouvre un wallet pour un client ; renvoie son identifiant."""
    r = client.post("/v1/wallets", json={"nom": "Client", "telephone": telephone}, headers=bearer(client, agent))
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


# ---------- BOLA : 404 ----------
def test_bola_un_agent_ne_lit_pas_le_wallet_d_un_autre(client: TestClient) -> None:
    wallet_awa = ouvrir_wallet(client, "awa", TEL_AWA)
    moussa = bearer(client, "moussa")
    r = client.get(f"/v1/wallets/{wallet_awa}", headers=moussa)
    inexistant = client.get("/v1/wallets/9999", headers=moussa)
    assert r.status_code == inexistant.status_code == 404
    assert r.json()["detail"].replace(str(wallet_awa), "X") == inexistant.json()["detail"].replace("9999", "X")
    assert client.get(f"/v1/wallets/{wallet_awa}/transactions", headers=moussa).status_code == 404
    assert client.post(f"/v1/wallets/{wallet_awa}/depots", json={"montant": 1000}, headers=moussa).status_code == 404
    assert client.get(f"/v1/wallets/{wallet_awa}", headers=bearer(client, "awa")).status_code == 200
    assert client.get(f"/v1/wallets/{wallet_awa}", headers=bearer(client, "fatou")).status_code == 200


def test_bola_transfert_depuis_le_wallet_d_un_autre(client: TestClient) -> None:
    wallet_awa = ouvrir_wallet(client, "awa", TEL_AWA)
    entetes = {**bearer(client, "moussa"), "X-Wallet-Id": str(wallet_awa), "Idempotency-Key": "cle-bola-0001"}
    r = client.post("/v1/transferts", json={"beneficiaire_tel": TEL_MODOU, "montant": 5000}, headers=entetes)
    assert r.status_code == 404


def test_bola_canal_websocket_d_un_autre_agent(client: TestClient, repo: MemoireRepository) -> None:
    jeton_moussa = connexion(client, "moussa")["access_token"]
    id_awa = repo.utilisateurs["awa"].id
    with pytest.raises(WebSocketDisconnect) as erreur:
        with client.websocket_connect(f"/ws/agents/{id_awa}?token={jeton_moussa}") as ws:
            ws.receive_json()
    assert erreur.value.code == 1008
