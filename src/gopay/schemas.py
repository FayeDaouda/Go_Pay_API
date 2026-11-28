"""Les schémas Pydantic : ce que l'API accepte en entrée et renvoie en sortie."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, computed_field, field_validator

# Types réutilisables
Telephone = Annotated[str, Field(pattern=r"^\+2217[05678]\d{7}$", examples=["+221770000000"])]
Montant = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=0)]
MontantTransfert = Annotated[Decimal, Field(ge=100, max_digits=12, decimal_places=0)]  # R1


def nettoyer_telephone(valeur: object) -> object:
    """Accepte « +221 77 000 00 00 » en retirant les espaces."""
    if isinstance(valeur, str):
        return valeur.replace(" ", "")
    return valeur


# ---------- Wallets ----------
class WalletIn(BaseModel):
    """Les données pour ouvrir un wallet."""

    nom: str = Field(min_length=2, max_length=100)
    telephone: Telephone
    type: Literal["client", "marchand"] = "client"
    region: str = Field(default="Dakar", min_length=2, max_length=50)

    @field_validator("telephone", mode="before")
    @classmethod
    def sans_espaces(cls, valeur: object) -> object:
        return nettoyer_telephone(valeur)


class WalletOut(BaseModel):
    """Un wallet renvoyé par l'API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    nom: str
    telephone: str
    type: str
    region: str
    solde: Decimal
    cree_le: datetime


class DepotIn(BaseModel):
    """Un dépôt sur un wallet."""

    montant: Montant


# ---------- Transferts ----------
class TransfertIn(BaseModel):
    """Un transfert local, d'au moins 100 FCFA (R1)."""

    beneficiaire_tel: Telephone
    montant: MontantTransfert

    @field_validator("beneficiaire_tel", mode="before")
    @classmethod
    def sans_espaces(cls, valeur: object) -> object:
        return nettoyer_telephone(valeur)


class TransfertOut(BaseModel):
    """Un transfert renvoyé par l'API, avec le total débité."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    expediteur_id: int
    beneficiaire_tel: str
    montant: Decimal
    frais: Decimal
    code_retrait: str
    statut: Literal["en_attente", "retire"]
    cree_le: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_debite(self) -> Decimal:
        """Montant + frais : ce qui sort réellement du wallet."""
        return self.montant + self.frais


# ---------- Transferts de la diaspora ----------
class TransfertDiasporaIn(BaseModel):
    """Un transfert payé en devise par la diaspora."""

    beneficiaire_tel: Telephone
    devise: Literal["EUR", "USD"]
    montant_devise: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]

    @field_validator("beneficiaire_tel", mode="before")
    @classmethod
    def sans_espaces(cls, valeur: object) -> object:
        return nettoyer_telephone(valeur)


class TransfertDiasporaOut(BaseModel):
    """Le transfert créé, avec le taux de change utilisé."""

    devise: str
    montant_devise: Decimal
    taux: Decimal
    transfert: TransfertOut


# ---------- Retraits ----------
class RetraitIn(BaseModel):
    """Un retrait : le code et le numéro du bénéficiaire."""

    code_retrait: str = Field(pattern=r"^\d{6}$")
    beneficiaire_tel: Telephone

    @field_validator("beneficiaire_tel", mode="before")
    @classmethod
    def sans_espaces(cls, valeur: object) -> object:
        return nettoyer_telephone(valeur)


class RetraitOut(BaseModel):
    """La confirmation d'un retrait."""

    transfert_id: int
    montant: Decimal
    statut: Literal["retire"]


# ---------- Paiements et historique ----------
class PaiementIn(BaseModel):
    """Un paiement chez un marchand."""

    marchand_id: int
    montant: Montant


class TransactionOut(BaseModel):
    """Une ligne d'historique renvoyée par l'API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    wallet_id: int
    type: str
    montant: Decimal
    frais: Decimal
    solde_apres: Decimal
    reference: str | None
    cree_le: datetime


class PageTransactions(BaseModel):
    """Une page d'historique et le curseur de la page suivante."""

    items: list[TransactionOut]
    next_cursor: int | None


# ---------- Webhooks des marchands ----------
class WebhookIn(BaseModel):
    """L'adresse où le marchand veut recevoir ses webhooks."""

    url: HttpUrl


class WebhookOut(BaseModel):
    """La configuration enregistrée, avec le secret de signature."""

    marchand_id: int
    url: str
    secret: str


# ---------- TD4 : comptes et jetons ----------
class JetonsOut(BaseModel):
    """La paire de jetons remise à la connexion (noms imposés par OAuth2)."""

    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"


class RefreshIn(BaseModel):
    """Le refresh token à échanger contre une nouvelle paire."""

    model_config = ConfigDict(extra="forbid")

    refresh_token: str


class UtilisateurIn(BaseModel):
    """La création d'un compte par un admin."""

    model_config = ConfigDict(extra="forbid")  # un champ inconnu donne 422 : pas de mass assignment

    login: str = Field(min_length=3, max_length=30, pattern=r"^[a-z0-9_.-]+$")
    mot_de_passe: str = Field(min_length=12, max_length=128)
    role: Literal["agent", "analyste", "admin"]


class UtilisateurOut(BaseModel):
    """Ce que l'API montre d'un compte : jamais l'empreinte du mot de passe."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    login: str
    role: str
    actif: bool


# ---------- TD5 : prédiction de fraude ----------
Periode = Literal["aucune", "tabaski", "korite", "magal", "gamou", "noel", "paques"]
Region = Literal[
    "Dakar", "Thies", "Diourbel", "Saint-Louis", "Kaolack", "Ziguinchor", "Louga",
    "Fatick", "Kolda", "Matam", "Tambacounda", "Kaffrine", "Kedougou", "Sedhiou",
]  # fmt: skip


class TransactionIn(BaseModel):
    """Les variables du modèle, avec leurs bornes : tout ce qui sort de ces bornes donne 422."""

    model_config = ConfigDict(extra="forbid")

    montant: int = Field(ge=100, le=2_000_000, description="Montant en FCFA")
    heure: int = Field(ge=0, le=23)
    jour_semaine: int = Field(ge=0, le=6, description="0 = lundi, 6 = dimanche")
    periode: Periode
    region: Region
    anciennete_wallet: int = Field(ge=0, le=20_000, description="Âge du wallet, en jours")
    nb_tx_24h: int = Field(ge=0, le=1_000, description="Transferts du même wallet sur les dernières 24 h")
    nouveau_beneficiaire: bool


class Contribution(BaseModel):
    variable: str
    contribution: float  # positive : pousse vers la fraude ; négative : vers la normale


class PredictionOut(BaseModel):
    score: float
    decision: Literal["bloquer", "confirmer", "accepter"]  # confirmer : code de confirmation par SMS (bonus)
    seuil: float
    seuil_confirmation: float | None = None
    model_version: str
    contributions: list[Contribution]


class JobOut(BaseModel):
    job_id: str
    statut: Literal["pending", "running", "done", "failed"]
    lignes: int
    traitees: int
    progression: float
    erreur: str | None = None
    resultat_url: str | None = None
