"""TD5 : le modèle de fraude en service. Chargement, score, explication."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import joblib
import numpy as np
import pandas as pd
import shap

CATEGORIELLES = ("periode", "region")
Decision = Literal["bloquer", "confirmer", "accepter"]


@dataclass
class ModeleFraude:
    pipeline: Any  # le Pipeline scikit-learn enregistré par entrainer.py
    explicateur: Any  # un shap.TreeExplainer sur le classifieur
    version: str
    seuil: float
    variables: list[str]
    seuil_confirmation: float | None = None  # bonus : absent des anciennes métadonnées, donc pas de zone confirmer

    def decider(self, score: float) -> Decision:
        """R12 : bloquer à partir du seuil ; bonus : confirmer par SMS entre les deux seuils ; sinon accepter."""
        if score >= self.seuil:
            return "bloquer"
        if self.seuil_confirmation is not None and score >= self.seuil_confirmation:
            return "confirmer"
        return "accepter"

    def scorer(self, donnees: pd.DataFrame) -> np.ndarray[Any, Any]:
        """Probabilité de fraude de chaque ligne (données brutes, dans n'importe quel ordre de colonnes)."""
        return np.asarray(self.pipeline.predict_proba(donnees[self.variables])[:, 1])

    def expliquer(self, ligne: pd.DataFrame, nombre: int = 3) -> list[tuple[str, float]]:
        """Les variables qui ont le plus pesé sur le score de CETTE ligne, avec leur contribution SHAP.

        Une contribution positive pousse vers la fraude, une négative vers la normale.
        Les colonnes produites par le one-hot (periode_tabaski, periode_noel...) sont regroupées
        sous leur variable d'origine (periode), pour parler le langage du métier.
        """
        transformee = self.pipeline.named_steps["pretraitement"].transform(ligne[self.variables])
        valeurs = np.asarray(self.explicateur.shap_values(transformee))[0]
        noms = self.pipeline.named_steps["pretraitement"].get_feature_names_out()
        par_variable: dict[str, float] = {}
        for nom, valeur in zip(noms, valeurs, strict=True):
            origine = next((c for c in CATEGORIELLES if nom.startswith(f"{c}_")), nom)
            par_variable[origine] = par_variable.get(origine, 0.0) + float(valeur)
        tri = sorted(par_variable.items(), key=lambda kv: abs(kv[1]), reverse=True)
        return [(nom, round(valeur, 4)) for nom, valeur in tri[:nombre]]


def charger(dossier: Path) -> ModeleFraude:
    """Lit le modèle et ses métadonnées. Lève FileNotFoundError si le dossier n'existe pas."""
    metadonnees = json.loads((dossier / "metadonnees.json").read_text(encoding="utf-8"))
    pipeline = joblib.load(dossier / "modele.joblib")  # joblib exécute du code : seulement nos propres fichiers
    explicateur = shap.TreeExplainer(pipeline.named_steps["classifieur"])
    return ModeleFraude(
        pipeline=pipeline,
        explicateur=explicateur,
        version=metadonnees["version"],
        seuil=float(metadonnees["seuil"]),
        variables=list(metadonnees["variables"]),
        seuil_confirmation=metadonnees.get("seuil_confirmation"),
    )
