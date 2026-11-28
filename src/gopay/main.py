"""Point d'entrée : crée l'application et branche les routes."""

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded

from gopay.errors import TropDeRequetes, installer_gestionnaires, probleme
from gopay.graphql_api import graphql_router
from gopay.ml import ModeleFraude, charger
from gopay.routers import auth, marchands, operations, predictions, wallets
from gopay.securite import limiteur
from gopay.temps_reel import router as temps_reel_router

journal = logging.getLogger("gopay")
DOSSIER_MODELE = Path(os.environ.get("GOPAY_MODELE", "modeles/fraude-1.0.0"))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """TD5 : avant le yield, le démarrage ; après le yield, l'arrêt."""
    app.state.modele = None
    try:
        app.state.modele = charger(DOSSIER_MODELE)
        journal.warning("Modèle de fraude %s chargé depuis %s", app.state.modele.version, DOSSIER_MODELE)
    except FileNotFoundError:
        # Choix : Go Pay démarre quand même (les transferts ne doivent pas tomber parce que le modèle manque),
        # mais /ready répond 503 et les routes de prédiction aussi.
        journal.warning("Aucun modèle dans %s : les routes de prédiction répondront 503", DOSSIER_MODELE)
    yield
    app.state.modele = None


app = FastAPI(
    title="Go Pay API",
    version="1.0.0",
    description="Transferts du wallet vers le cash : REST, GraphQL, gRPC, temps réel, scoring de fraude (ISM Dakar).",
    lifespan=lifespan,
)

installer_gestionnaires(app)
app.state.limiter = limiteur  # TD4 : slowapi cherche le limiteur ici


@app.exception_handler(RateLimitExceeded)
async def trop_de_requetes(request: Request, exc: RateLimitExceeded) -> Response:
    """429 au format Problem Details, avec Retry-After et les en-têtes X-RateLimit-*."""
    e = TropDeRequetes(f"Limite dépassée : {exc.detail}. Réessayez plus tard.")
    reponse = probleme(request, e.status, e.code, e.titre, e.detail)
    return limiteur._inject_headers(reponse, request.state.view_rate_limit)


app.include_router(auth.router)
app.include_router(wallets.router)
app.include_router(operations.router)
app.include_router(marchands.router)
app.include_router(predictions.router)
app.include_router(temps_reel_router)
app.include_router(graphql_router, prefix="/graphql")

# L'interface web : des fichiers statiques servis par la même application, sur /app
DOSSIER_FRONT = Path(__file__).parent / "static"
app.mount("/app", StaticFiles(directory=DOSSIER_FRONT, html=True), name="front")


@app.get("/", include_in_schema=False)
def accueil() -> RedirectResponse:
    """Ouvre l'interface web."""
    return RedirectResponse("/app/")


@app.get("/health", tags=["Supervision"])
def health() -> dict[str, str]:
    """Le processus est-il vivant ? Ne consulte rien : si elle échoue, on redémarre le conteneur."""
    return {"statut": "ok"}


@app.get("/ready", tags=["Supervision"])
def ready(request: Request) -> JSONResponse:
    """Peut-il servir du trafic ? 503 tant que le modèle n'est pas chargé."""
    modele: ModeleFraude | None = getattr(request.app.state, "modele", None)
    if modele is None:
        return JSONResponse({"statut": "pas_pret", "raison": "modele_absent"}, status_code=503)
    return JSONResponse({"statut": "pret", "model_version": modele.version})
