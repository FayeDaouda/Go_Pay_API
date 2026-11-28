"""TD5 : entraîne le modèle de fraude et l'enregistre dans modeles/fraude-<version>/.

Lancement : uv run python entrainer.py
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import joblib
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, precision_score, recall_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder

VERSION = "1.0.0"
SEUIL = 0.8  # règle R12 : un score supérieur ou égal bloque le transfert
SEUIL_CONFIRMATION = 0.3  # bonus : entre 0,3 et 0,8, on demande une confirmation par SMS au lieu de bloquer
CATEGORIELLES = ["periode", "region"]
NUMERIQUES = ["montant", "heure", "jour_semaine", "anciennete_wallet", "nb_tx_24h", "nouveau_beneficiaire"]
VARIABLES = NUMERIQUES + CATEGORIELLES
CIBLE = "est_fraude"


def evaluer(vrais: pd.Series, scores: pd.Series, seuil: float) -> dict[str, float]:
    """PR-AUC sur les scores, puis rappel et précision des décisions prises au seuil."""
    decisions = scores >= seuil
    return {
        "pr_auc": round(float(average_precision_score(vrais, scores)), 4),
        "rappel_au_seuil": round(float(recall_score(vrais, decisions, zero_division=0)), 4),
        "precision_au_seuil": round(float(precision_score(vrais, decisions, zero_division=0)), 4),
    }


def zones(vrais: pd.Series, scores: pd.Series) -> dict[str, dict[str, int]]:
    """Combien de fraudes et de clients honnêtes tombent dans chaque zone de décision."""
    decisions = pd.cut(
        scores,
        bins=[-0.01, SEUIL_CONFIRMATION, SEUIL, 1.01],
        right=False,
        labels=["accepter", "confirmer", "bloquer"],
    )
    return {
        str(zone): {
            "fraudes": int(((decisions == zone) & (vrais == 1)).sum()),
            "honnetes": int(((decisions == zone) & (vrais == 0)).sum()),
        }
        for zone in ["accepter", "confirmer", "bloquer"]
    }


def main() -> None:
    df = pd.read_csv("data/transactions_fetes.csv")

    # 1. Découpage TEMPOREL : on apprend sur le passé (mois 1 à 9), on évalue sur le futur (mois 10 à 12).
    train, test = df[df.mois <= 9], df[df.mois >= 10]
    print(f"Entraînement : {len(train)} lignes, test : {len(test)} lignes, fraudes en test : {test[CIBLE].mean():.2%}")

    # 2. Tout le prétraitement est DANS le pipeline : l'API n'aura qu'à lui donner les données brutes.
    pretraitement = ColumnTransformer(
        [("categories", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORIELLES)],
        remainder="passthrough",  # les variables numériques passent telles quelles
        verbose_feature_names_out=False,
    )
    modele = Pipeline(
        [
            ("pretraitement", pretraitement),
            (
                "classifieur",
                HistGradientBoostingClassifier(max_depth=4, learning_rate=0.05, max_iter=300, random_state=0),
            ),
        ]
    )
    modele.fit(train[VARIABLES], train[CIBLE])

    # 3. Évaluation sur la période de test, et comparaison avec une règle fixe « à la main ».
    scores = pd.Series(modele.predict_proba(test[VARIABLES])[:, 1], index=test.index)
    metriques = evaluer(test[CIBLE], scores, SEUIL)
    regle = (test.montant >= 50_000).astype(float)  # l'ancienne règle : un gros montant est suspect
    metriques_regle = evaluer(test[CIBLE], regle, 0.5)
    print(f"Modèle  : {metriques}")
    print(f"Règle   : {metriques_regle}")
    print(f"Base    : PR-AUC d'un modèle au hasard = {test[CIBLE].mean():.4f}")
    repartition = zones(test[CIBLE], scores)
    for zone, effectifs in repartition.items():
        print(f"Zone {zone:9s} : {effectifs['fraudes']:3d} fraudes, {effectifs['honnetes']:4d} clients honnêtes")

    # 4. Enregistrement : le modèle et ses métadonnées, dans un dossier versionné.
    dossier = Path("modeles") / f"fraude-{VERSION}"
    dossier.mkdir(parents=True, exist_ok=True)
    joblib.dump(modele, dossier / "modele.joblib")
    metadonnees = {
        "version": VERSION,
        "entraine_le": datetime.now(UTC).isoformat(timespec="seconds"),
        "variables": VARIABLES,
        "seuil": SEUIL,
        "seuil_confirmation": SEUIL_CONFIRMATION,
        "metriques_test": metriques,
        "metriques_regle_montant": metriques_regle,
        "zones_test": repartition,
        "donnees": {"fichier": "data/transactions_fetes.csv", "train": "mois 1 à 9", "test": "mois 10 à 12"},
    }
    (dossier / "metadonnees.json").write_text(json.dumps(metadonnees, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Modèle enregistré dans {dossier}")


if __name__ == "__main__":
    main()
