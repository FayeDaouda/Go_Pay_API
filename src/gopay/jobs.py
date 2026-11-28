"""TD5 : les traitements par lots et leur suivi."""

import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pandas as pd

from gopay.ml import ModeleFraude

TAILLE_PAQUET = 2_000  # on note les lignes par paquets, pour suivre la progression


@dataclass
class Job:
    id: str
    proprietaire: str  # login de l'analyste qui a lancé le job
    lignes: int
    statut: str = "pending"  # pending → running → done ou failed
    traitees: int = 0
    erreur: str | None = None
    resultat: str | None = None  # le CSV produit, quand statut = done
    cree_le: datetime = field(default_factory=lambda: datetime.now(UTC))


class StockJobs:
    """Les jobs, en mémoire. Même limite que les autres stockages du projet : un seul processus."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._verrou = threading.Lock()

    def creer(self, proprietaire: str, lignes: int) -> Job:
        """Enregistre un nouveau job au statut pending."""
        job = Job(id=uuid.uuid4().hex, proprietaire=proprietaire, lignes=lignes)  # imprévisible, pas 1, 2, 3
        with self._verrou:
            self._jobs[job.id] = job
        return job

    def lire(self, job_id: str) -> Job | None:
        """Le job demandé, ou None s'il n'existe pas."""
        return self._jobs.get(job_id)


def traiter_lot(job: Job, modele: ModeleFraude, donnees: pd.DataFrame) -> None:
    """Exécutée APRÈS la réponse 202, par BackgroundTasks. Ne doit jamais lever d'exception."""
    job.statut = "running"
    try:
        scores = []
        for debut in range(0, len(donnees), TAILLE_PAQUET):
            paquet = donnees.iloc[debut : debut + TAILLE_PAQUET]
            scores.extend(modele.scorer(paquet).tolist())  # vectorisé : 2 000 lignes en un appel
            job.traitees = debut + len(paquet)
        resultat = pd.DataFrame(
            {
                "ligne": range(1, len(donnees) + 1),
                "score": [round(s, 4) for s in scores],
                "decision": ["bloquer" if s >= modele.seuil else "accepter" for s in scores],
            }
        )
        job.resultat = resultat.to_csv(index=False)
        job.statut = "done"
    except Exception as exc:  # une tâche de fond n'a personne à qui renvoyer l'erreur : on la range dans le job
        job.erreur = f"Échec du traitement : {type(exc).__name__}"
        job.statut = "failed"
