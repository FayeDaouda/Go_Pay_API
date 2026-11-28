"""Point d'entrée : crée l'application et branche les routes."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded

from gopay.errors import TropDeRequetes, installer_gestionnaires, probleme
from gopay.graphql_api import graphql_router
from gopay.routers import auth, marchands, operations, wallets
from gopay.securite import limiteur
from gopay.temps_reel import router as temps_reel_router

app = FastAPI(
    title="Go Pay API",
    version="1.0.0",
    description="API de transfert d'argent du wallet vers le cash : REST, GraphQL, gRPC et temps réel (ISM Dakar).",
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
    """Vérifie que l'API répond."""
    return {"statut": "ok"}
