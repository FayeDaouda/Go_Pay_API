"""TD4 : mots de passe, jetons JWT, révocation et limitation de débit."""

import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from pwdlib import PasswordHash
from slowapi import Limiter
from slowapi.util import get_remote_address

from gopay.errors import NonAuthentifie
from gopay.models import Utilisateur
from gopay.repository import MemoireRepository

# La clé qui signe les jetons : 32 octets aléatoires au moins, lue dans l'environnement.
# Sans variable, on en tire une au hasard : pratique en développement, mais les jetons
# deviennent invalides à chaque redémarrage du serveur.
CLE_JWT = os.environ.get("GOPAY_JWT_SECRET") or secrets.token_urlsafe(32)
ALGORITHME = "HS256"
DUREE_ACCESS = timedelta(minutes=15)
DUREE_REFRESH = timedelta(days=7)

hacheur = PasswordHash.recommended()  # Argon2id
# Limitation de débit, par adresse IP : avant la connexion, on ne sait pas encore qui appelle.
# headers_enabled=True ajoute X-RateLimit-Limit, X-RateLimit-Remaining et, au-delà, Retry-After.
limiteur = Limiter(key_func=get_remote_address, headers_enabled=True)

# Une empreinte calculée une fois : on la vérifie quand le login n'existe pas,
# pour que la réponse prenne le même temps qu'avec un mauvais mot de passe.
_EMPREINTE_LEURRE = hacheur.hash(secrets.token_urlsafe(16))


def hacher(mot_de_passe: str) -> str:
    """L'empreinte Argon2id du mot de passe (le sel et les paramètres sont dedans)."""
    return hacheur.hash(mot_de_passe)


def authentifier(repo: MemoireRepository, login: str, mot_de_passe: str) -> Utilisateur:
    """Vérifie le couple login / mot de passe. Même message d'erreur dans tous les cas d'échec."""
    utilisateur = repo.utilisateur(login)
    if utilisateur is None:
        hacheur.verify(mot_de_passe, _EMPREINTE_LEURRE)
        raise NonAuthentifie("Identifiant ou mot de passe incorrect.")
    valide, nouvelle_empreinte = hacheur.verify_and_update(mot_de_passe, utilisateur.empreinte)
    if not valide or not utilisateur.actif:
        raise NonAuthentifie("Identifiant ou mot de passe incorrect.")
    if nouvelle_empreinte is not None:  # paramètres Argon2 durcis depuis : on met l'empreinte à jour
        utilisateur.empreinte = nouvelle_empreinte
    return utilisateur


def creer_jeton(utilisateur: Utilisateur, type_: str, duree: timedelta) -> tuple[str, str]:
    """Renvoie (jeton, jti). type_ vaut "access" ou "refresh"."""
    maintenant = datetime.now(UTC)
    jti = uuid.uuid4().hex
    claims = {
        "sub": utilisateur.login,
        "role": utilisateur.role,
        "type": type_,
        "ver": utilisateur.version_jeton,
        "iat": maintenant,
        "exp": maintenant + duree,
        "jti": jti,
    }
    return jwt.encode(claims, CLE_JWT, algorithm=ALGORITHME), jti


def emettre_paire(repo: MemoireRepository, utilisateur: Utilisateur) -> dict[str, str]:
    """Un access token court et un refresh token long, dont on retient le jti."""
    access, _ = creer_jeton(utilisateur, "access", DUREE_ACCESS)
    refresh, jti = creer_jeton(utilisateur, "refresh", DUREE_REFRESH)
    repo.refresh_actifs[jti] = utilisateur.login
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer"}


def decoder(repo: MemoireRepository, jeton: str, type_attendu: str) -> tuple[Utilisateur, dict[str, Any]]:
    """Vérifie signature, expiration, type, version et révocation. Renvoie l'utilisateur et les claims."""
    try:
        claims: dict[str, Any] = jwt.decode(jeton, CLE_JWT, algorithms=[ALGORITHME])  # l'algorithme est imposé
    except jwt.ExpiredSignatureError:
        raise NonAuthentifie("Jeton expiré.") from None
    except jwt.InvalidTokenError:
        raise NonAuthentifie("Jeton invalide.") from None
    if claims.get("type") != type_attendu:
        raise NonAuthentifie("Type de jeton incorrect.")
    utilisateur = repo.utilisateur(claims["sub"])
    if utilisateur is None or not utilisateur.actif or claims.get("ver") != utilisateur.version_jeton:
        raise NonAuthentifie("Jeton révoqué.")
    if claims["jti"] in repo.access_revoques:
        raise NonAuthentifie("Jeton révoqué.")
    return utilisateur, claims


def renouveler(repo: MemoireRepository, refresh: str) -> dict[str, str]:
    """Rotation : un refresh token ne sert qu'une fois. S'il revient, on suppose un vol."""
    utilisateur, claims = decoder(repo, refresh, "refresh")
    jti = claims["jti"]
    if jti in repo.refresh_utilises:
        utilisateur.version_jeton += 1  # tous les jetons du compte deviennent invalides
        raise NonAuthentifie("Refresh token déjà utilisé : tous les jetons du compte sont révoqués.")
    if repo.refresh_actifs.pop(jti, None) is None:
        raise NonAuthentifie("Jeton révoqué.")
    repo.refresh_utilises[jti] = utilisateur.login
    return emettre_paire(repo, utilisateur)


def revoquer_access(repo: MemoireRepository, claims: dict[str, Any]) -> None:
    """Déconnexion : le jti est refusé jusqu'à son expiration naturelle."""
    repo.access_revoques[claims["jti"]] = int(claims["exp"])


COMPTES_DEMO = {"fatou": "admin", "awa": "agent", "moussa": "agent", "ibrahima": "analyste"}


def creer_comptes_demo(repo: MemoireRepository, mot_de_passe: str) -> None:
    """Quatre comptes pour tester à la main : un admin, deux agents, un analyste."""
    for login, role in COMPTES_DEMO.items():
        if repo.utilisateur(login) is None:
            repo.creer_utilisateur(login, hacher(mot_de_passe), role)
