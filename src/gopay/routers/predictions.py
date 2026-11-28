"""TD5 : prédiction de fraude en ligne et par lots."""

import pandas as pd
from fastapi import APIRouter

from gopay.dependencies import AgentOuAdmin, Modele
from gopay.schemas import Contribution, PredictionOut, TransactionIn

router = APIRouter(tags=["Prédiction de fraude"])


@router.post("/v1/predict")
def predire(transaction: TransactionIn, modele: Modele, agent: AgentOuAdmin) -> PredictionOut:
    """Une transaction, une réponse immédiate. Route en def : le calcul tourne dans un thread."""
    ligne = pd.DataFrame([transaction.model_dump()])
    score = float(modele.scorer(ligne)[0])
    return PredictionOut(
        score=round(score, 4),
        decision="bloquer" if score >= modele.seuil else "accepter",
        seuil=modele.seuil,
        model_version=modele.version,
        contributions=[Contribution(variable=v, contribution=c) for v, c in modele.expliquer(ligne)],
    )
