"""Tests du TD5 : le modèle réel, chargé par lifespan, et de vrais jetons."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from gopay.dependencies import get_jobs, get_repository
from gopay.jobs import StockJobs
from gopay.main import app
from gopay.ml import ModeleFraude
from gopay.repository import MemoireRepository
from gopay.securite import COMPTES_DEMO, hacher, limiteur

MDP = "mot-de-passe-de-test"
EMPREINTE = hacher(MDP)
SUSPECTE = {
    "montant": 450_000, "heure": 3, "jour_semaine": 2, "periode": "aucune", "region": "Dakar",
    "anciennete_wallet": 5, "nb_tx_24h": 6, "nouveau_beneficiaire": True,
}  # fmt: skip
ORDINAIRE = {**SUSPECTE, "montant": 15_000, "heure": 14, "anciennete_wallet": 800, "nb_tx_24h": 1,
             "nouveau_beneficiaire": False}  # fmt: skip
A_CONFIRMER = {
    "montant": 30_400, "heure": 5, "jour_semaine": 6, "periode": "aucune", "region": "Thies",
    "anciennete_wallet": 732, "nb_tx_24h": 2, "nouveau_beneficiaire": True,
}  # fmt: skip  # score d'environ 0,56 : ni accepté d'office, ni bloqué
EN_TETE = "montant,heure,jour_semaine,periode,region,anciennete_wallet,nb_tx_24h,nouveau_beneficiaire\n"


@pytest.fixture
def client() -> Iterator[TestClient]:
    repo = MemoireRepository()
    for login, role in COMPTES_DEMO.items():
        repo.creer_utilisateur(login, EMPREINTE, role)
    repo.creer_utilisateur("khady", EMPREINTE, "analyste")  # un second analyste, pour le test BOLA des jobs
    jobs = StockJobs()
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_jobs] = lambda: jobs
    limiteur.reset()
    with TestClient(app) as client:  # le bloc with exécute lifespan, donc charge le modèle
        yield client
    app.dependency_overrides.clear()


def bearer(client: TestClient, login: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": login, "password": MDP})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_ready_et_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"statut": "ok"}
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"statut": "pret", "model_version": "1.0.0"}


def test_ready_503_sans_modele(client: TestClient) -> None:
    app.state.modele = None
    assert client.get("/ready").status_code == 503
    r = client.post("/v1/predict", json=SUSPECTE, headers=bearer(client, "awa"))
    assert r.status_code == 503


def test_predict_bloque_une_transaction_suspecte(client: TestClient) -> None:
    r = client.post("/v1/predict", json=SUSPECTE, headers=bearer(client, "awa"))
    assert r.status_code == 200
    corps = r.json()
    assert corps["score"] >= 0.8
    assert corps["decision"] == "bloquer"
    assert corps["model_version"] == "1.0.0"
    assert len(corps["contributions"]) == 3
    assert all(c["contribution"] > 0 for c in corps["contributions"])  # tout pousse vers la fraude


def test_predict_accepte_une_transaction_ordinaire(client: TestClient) -> None:
    corps = client.post("/v1/predict", json=ORDINAIRE, headers=bearer(client, "awa")).json()
    assert corps["score"] < 0.8
    assert corps["decision"] == "accepter"


@pytest.mark.parametrize(
    "champ, valeur",
    [("periode", "ramadan"), ("heure", 24), ("montant", -5), ("region", "Paris"), ("inconnu", 1)],
)
def test_predict_schema_strict(client: TestClient, champ: str, valeur: object) -> None:
    r = client.post("/v1/predict", json={**SUSPECTE, champ: valeur}, headers=bearer(client, "awa"))
    assert r.status_code == 422


def test_predict_roles(client: TestClient) -> None:
    assert client.post("/v1/predict", json=SUSPECTE).status_code == 401
    assert client.post("/v1/predict", json=SUSPECTE, headers=bearer(client, "ibrahima")).status_code == 403


def test_batch_complet(client: TestClient) -> None:
    analyste = bearer(client, "ibrahima")
    csv = EN_TETE + "450000,3,2,aucune,Dakar,5,6,1\n" + "15000,14,2,aucune,Dakar,800,1,0\n"
    r = client.post("/v1/predict/batch", files={"fichier": ("lot.csv", csv, "text/csv")}, headers=analyste)
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    assert r.headers["location"] == f"/jobs/{job_id}"
    # Avec TestClient, la tâche de fond s'exécute avant le retour de l'appel : le job est déjà fini.
    suivi = client.get(f"/jobs/{job_id}", headers=analyste).json()
    assert suivi["statut"] == "done"
    assert suivi["progression"] == 1.0
    resultat = client.get(suivi["resultat_url"], headers=analyste)
    assert resultat.headers["content-type"].startswith("text/csv")
    lignes = resultat.text.strip().splitlines()
    assert lignes[0] == "ligne,score,decision"
    assert lignes[1].endswith(",bloquer") and lignes[2].endswith(",accepter")


def test_batch_refuse_un_fichier_invalide_tout_de_suite(client: TestClient) -> None:
    analyste = bearer(client, "ibrahima")
    manque = "montant,heure\n1000,3\n"
    r = client.post("/v1/predict/batch", files={"fichier": ("a.csv", manque, "text/csv")}, headers=analyste)
    assert r.status_code == 422
    assert "Colonnes manquantes" in r.json()["detail"]
    mauvaise = EN_TETE + "1000,3,2,ramadan,Dakar,5,6,1\n"
    r = client.post("/v1/predict/batch", files={"fichier": ("b.csv", mauvaise, "text/csv")}, headers=analyste)
    assert r.status_code == 422
    assert r.json()["detail"].startswith("Ligne 1, colonne periode")


def test_batch_reserve_aux_analystes_et_job_prive(client: TestClient) -> None:
    csv = EN_TETE + "15000,14,2,aucune,Dakar,800,1,0\n"
    fichier = {"fichier": ("lot.csv", csv, "text/csv")}
    assert client.post("/v1/predict/batch", files=fichier, headers=bearer(client, "awa")).status_code == 403
    job_id = client.post("/v1/predict/batch", files=fichier, headers=bearer(client, "ibrahima")).json()["job_id"]
    assert client.get(f"/jobs/{job_id}", headers=bearer(client, "fatou")).status_code == 200  # l'admin voit tout
    autre = {"Authorization": bearer(client, "fatou")["Authorization"]}
    assert client.get("/jobs/inconnu", headers=autre).status_code == 404


def test_un_analyste_ne_lit_pas_le_job_d_un_autre(client: TestClient) -> None:
    """Exercice : BOLA sur les jobs. khady reçoit 404, comme pour un job qui n'existe pas."""
    csv = EN_TETE + "15000,14,2,aucune,Dakar,800,1,0\n"
    fichier = {"fichier": ("lot.csv", csv, "text/csv")}
    job_id = client.post("/v1/predict/batch", files=fichier, headers=bearer(client, "ibrahima")).json()["job_id"]
    khady = bearer(client, "khady")
    assert client.get(f"/jobs/{job_id}", headers=khady).status_code == 404
    assert client.get(f"/jobs/{job_id}/resultat", headers=khady).status_code == 404
    assert client.get(f"/jobs/{job_id}", headers=bearer(client, "ibrahima")).status_code == 200  # le propriétaire, oui


def test_batch_refuse_un_fichier_trop_volumineux(client: TestClient) -> None:
    """OWASP API4 : plus de 5 Mo donne 413, sans lire tout le fichier en mémoire."""
    enorme = EN_TETE + "15000,14,2,aucune,Dakar,800,1,0\n" * 200_000  # environ 6,4 Mo
    r = client.post(
        "/v1/predict/batch", files={"fichier": ("gros.csv", enorme, "text/csv")}, headers=bearer(client, "ibrahima")
    )
    assert r.status_code == 413


# ---------- Bonus : la décision « confirmer » entre 0,3 et 0,8 ----------
def test_decider_trois_zones() -> None:
    modele = ModeleFraude(pipeline=None, explicateur=None, version="test", seuil=0.8, variables=[])
    assert modele.decider(0.9) == "bloquer"
    assert modele.decider(0.5) == "accepter"  # anciennes métadonnées sans seuil_confirmation : pas de zone confirmer
    modele.seuil_confirmation = 0.3
    assert [modele.decider(s) for s in (0.29, 0.3, 0.79, 0.8)] == ["accepter", "confirmer", "confirmer", "bloquer"]


def test_predict_demande_une_confirmation(client: TestClient) -> None:
    corps = client.post("/v1/predict", json=A_CONFIRMER, headers=bearer(client, "awa")).json()
    assert 0.3 <= corps["score"] < 0.8
    assert corps["decision"] == "confirmer"
    assert corps["seuil_confirmation"] == 0.3


def test_batch_trois_decisions(client: TestClient) -> None:
    analyste = bearer(client, "ibrahima")
    csv = (
        EN_TETE
        + "450000,3,2,aucune,Dakar,5,6,1\n"
        + "30400,5,6,aucune,Thies,732,2,1\n"
        + "15000,14,2,aucune,Dakar,800,1,0\n"
    )
    job_id = client.post("/v1/predict/batch", files={"fichier": ("lot.csv", csv, "text/csv")}, headers=analyste).json()[
        "job_id"
    ]
    lignes = client.get(f"/jobs/{job_id}/resultat", headers=analyste).text.strip().splitlines()[1:]
    assert [ligne.rsplit(",", 1)[1] for ligne in lignes] == ["bloquer", "confirmer", "accepter"]
