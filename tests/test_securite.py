"""Tests du TD4 : de vrais jetons, sans remplacer l'authentification."""

from collections.abc import Iterator
from datetime import timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from gopay.dependencies import get_antifraude, get_idempotence, get_repository
from gopay.idempotence import StockIdempotence
from gopay.main import app
from gopay.repository import MemoireRepository
from gopay.securite import COMPTES_DEMO, creer_jeton, hacher, limiteur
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
    limiteur.reset()  # chaque test repart avec un compteur de débit vide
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


# ---------- Authentification : 401 ----------
def test_sans_jeton_401(client: TestClient) -> None:
    r = client.get("/v1/wallets/1")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.headers["content-type"] == "application/problem+json"


def test_connexion_et_profil(client: TestClient) -> None:
    jetons = connexion(client, "awa")
    assert jetons["token_type"] == "bearer"
    r = client.get("/v1/moi", headers={"Authorization": f"Bearer {jetons['access_token']}"})
    assert r.json() == {"id": 2, "login": "awa", "role": "agent", "actif": True}
    assert "empreinte" not in r.text


def test_mauvais_mot_de_passe_et_login_inconnu_meme_reponse(client: TestClient) -> None:
    a = client.post("/auth/token", data={"username": "awa", "password": "faux"})
    b = client.post("/auth/token", data={"username": "personne", "password": "faux"})
    assert a.status_code == b.status_code == 401
    assert a.json()["detail"] == b.json()["detail"]


def test_jeton_modifie_refuse(client: TestClient) -> None:
    jeton = connexion(client, "awa")["access_token"]
    claims = {**jwt.decode(jeton, options={"verify_signature": False}), "role": "admin"}  # agent → admin
    faux = jwt.encode(claims, "cle-de-l-attaquant-qui-devine-mal-2026", "HS256")
    assert client.get("/v1/moi", headers={"Authorization": f"Bearer {faux}"}).status_code == 401


def test_jeton_expire_refuse(client: TestClient, repo: MemoireRepository) -> None:
    perime, _ = creer_jeton(repo.utilisateurs["awa"], "access", timedelta(minutes=-1))
    r = client.get("/v1/moi", headers={"Authorization": f"Bearer {perime}"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Jeton expiré."


# ---------- Rôles : 403 ----------
def test_analyste_ne_fait_pas_de_retrait(client: TestClient) -> None:
    corps = {"code_retrait": "123456", "beneficiaire_tel": TEL_MODOU}
    r = client.post("/v1/retraits", json=corps, headers=bearer(client, "ibrahima"))
    assert r.status_code == 403


def test_graphql_reserve_aux_analystes(client: TestClient) -> None:
    requete = {"query": "{ wallets { id } }"}
    assert client.post("/graphql", json=requete, headers=bearer(client, "awa")).status_code == 403
    assert client.post("/graphql", json=requete, headers=bearer(client, "ibrahima")).status_code == 200


# ---------- Renouvellement et révocation ----------
def test_refresh_rotation_et_detection_de_vol(client: TestClient) -> None:
    premier = connexion(client, "awa")["refresh_token"]
    r = client.post("/auth/refresh", json={"refresh_token": premier})
    assert r.status_code == 200
    second = r.json()["refresh_token"]
    # Le premier refresh revient : quelqu'un l'a copié. Tous les jetons du compte tombent.
    assert client.post("/auth/refresh", json={"refresh_token": premier}).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": second}).status_code == 401


def test_un_access_token_ne_sert_pas_de_refresh(client: TestClient) -> None:
    access = connexion(client, "awa")["access_token"]
    assert client.post("/auth/refresh", json={"refresh_token": access}).status_code == 401


def test_deconnexion(client: TestClient) -> None:
    entetes = bearer(client, "awa")
    assert client.post("/auth/logout", headers=entetes).status_code == 204
    assert client.get("/v1/moi", headers=entetes).status_code == 401


def test_compte_desactive(client: TestClient) -> None:
    awa = bearer(client, "awa")
    r = client.post("/v1/admin/utilisateurs/awa/desactiver", headers=bearer(client, "fatou"))
    assert r.json()["actif"] is False
    assert client.get("/v1/moi", headers=awa).status_code == 401


def test_mass_assignment_refuse(client: TestClient) -> None:
    corps = {"login": "khady", "mot_de_passe": "un-long-mot-de-passe", "role": "agent", "actif": False}
    r = client.post("/v1/admin/utilisateurs", json=corps, headers=bearer(client, "fatou"))
    assert r.status_code == 422


# ---------- Débit : 429 ----------
def test_limite_de_connexion(client: TestClient) -> None:
    for _ in range(5):
        assert client.post("/auth/token", data={"username": "awa", "password": "faux"}).status_code == 401
    r = client.post("/auth/token", data={"username": "awa", "password": "faux"})
    assert r.status_code == 429
    assert "retry-after" in r.headers
    assert r.headers["content-type"] == "application/problem+json"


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


def test_liste_des_wallets_limitee_a_l_agent(client: TestClient) -> None:
    ouvrir_wallet(client, "awa", TEL_AWA)
    ouvrir_wallet(client, "moussa", TEL_MODOU)
    assert [w["telephone"] for w in client.get("/v1/wallets", headers=bearer(client, "awa")).json()] == [TEL_AWA]
    assert len(client.get("/v1/wallets", headers=bearer(client, "fatou")).json()) == 2  # l'admin voit tout
    assert client.get("/v1/wallets", headers=bearer(client, "ibrahima")).status_code == 403
