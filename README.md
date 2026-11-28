# Go Pay API

API de transfert d'argent du wallet vers le cash, réalisée pendant les TD1 à TD5 du module
« Développement moderne avec Python (API) », Master 2 DATA-IA, ISM Dakar.

| Tag   | Contenu |
|-------|---------|
| `td1` | API REST : wallets, dépôts, transferts avec code de retrait, retraits, paiements marchands, historique paginé, erreurs au format Problem Details |
| `td2` | Idempotence, verrou par wallet, client de change résilient (délais, nouvelles tentatives, Retry-After), transferts de la diaspora, filtres de l'historique |
| `td3` | GraphQL avec DataLoader, service anti-fraude FraudCheck en gRPC, alertes WebSocket, suivi SSE, webhooks signés vers les marchands |
| `td4` | Connexion avec jetons JWT (access et refresh), rôles agent, analyste et admin, faille BOLA démontrée puis corrigée, limitation à 5 connexions par minute ; interface web avec écran de connexion |
| `td5` | Modèle de scoring de fraude appris sur les données (`entrainer.py`), chargé au démarrage, servi par `POST /v1/predict` avec explication SHAP, prédiction par lots avec suivi de job, sondes `/health` et `/ready` |

## Installation

```bash
uv sync
cp .env.example .env    # puis remplir les deux variables
```

Le fichier `.env` n'est jamais commité. Il contient :

- `GOPAY_JWT_SECRET` : la clé qui signe les jetons, à générer avec
  `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"` ;
- `GOPAY_MDP_DEMO` : le mot de passe commun des quatre comptes de démonstration.

## Lancer les services

Chaque service tourne dans son propre terminal, depuis ce dossier.

| Service | Commande | Adresse |
|---------|----------|---------|
| API Go Pay | `uv run --env-file .env fastapi dev src/gopay/main.py` | http://127.0.0.1:8000/docs |
| Service de change simulé | `uv run fastapi dev mock_change.py --port 8001` | http://127.0.0.1:8001/taux?de=EUR |
| FraudCheck (gRPC) | `uv run python -m gopay.fraude.serveur` | localhost:50051 |
| Marchand de démonstration | `MARCHAND_SECRET=<secret> uv run fastapi dev marchand_demo.py --port 8002` | http://127.0.0.1:8002/recus |

Si le port 8000 est déjà pris, ajoutez `--port 8010` à la commande de l'API, et donnez la même adresse
aux scripts : `GOPAY_API=http://127.0.0.1:8010`.

## Comptes et rôles (TD4)

Chaque appel porte un jeton obtenu sur `POST /auth/token` (formulaire `username`, `password`). Dans `/docs`,
le bouton **Authorize** s'en charge.

| Compte | Rôle | Ce qu'il peut faire |
|--------|------|---------------------|
| `awa`, `moussa` | agent | ouvrir des wallets, déposer, transférer, payer, payer les retraits, recevoir les alertes ; seulement sur **ses** wallets |
| `ibrahima` | analyste | lire les chiffres avec GraphQL, sans aucune opération |
| `fatou` | admin | tout, sur tous les wallets ; créer et désactiver des comptes, configurer les webhooks |

- **401** : jeton absent, invalide, expiré ou révoqué (avec l'en-tête `WWW-Authenticate: Bearer`).
- **403** : connecté, mais le rôle ne permet pas l'opération.
- **404** : le wallet d'un autre agent répond comme un wallet inexistant, pour ne rien révéler (correction BOLA).
- **429** : plus de 5 tentatives de connexion par minute, avec l'en-tête `Retry-After`.

L'access token vit 15 minutes, le refresh token 7 jours. `POST /auth/refresh` échange un refresh token
une seule fois : s'il revient, tous les jetons du compte sont révoqués (détection de vol).
`POST /auth/logout` révoque l'access token.

## Scoring de fraude (TD5)

Les règles fixes (« bloquer au-dessus de 50 000 FCFA ») bloquent surtout des familles honnêtes pendant les fêtes :
à la Tabaski, le montant médian passe de 9 900 à 25 500 FCFA alors que le taux de fraude reste autour de 2 à 3 %.
Le modèle connaît la période et apprend qu'un gros montant y est normal.

```bash
uv run python entrainer.py   # produit modeles/fraude-1.0.0/ (modèle et métadonnées, déjà commités)
```

L'entraînement se fait sur les mois 1 à 9 et l'évaluation sur les mois 10 à 12 de `data/transactions_fetes.csv`
(20 000 transferts fictifs, 2,4 % de fraudes) :

| | PR-AUC | Précision au seuil | Rappel au seuil |
|---|---|---|---|
| Modèle (HistGradientBoosting, seuil 0,8) | 0,525 | 0,89 | 0,06 |
| Règle « montant ≥ 50 000 FCFA » | 0,039 | 0,09 | 0,22 |
| Hasard | 0,026 | | |

| Route | Rôles | Rôle |
|-------|-------|------|
| `POST /v1/predict` | agent, admin | score, décision (`bloquer`, `confirmer` ou `accepter`) et les 3 variables qui ont le plus pesé (SHAP) |
| `POST /v1/predict/batch` | analyste, admin | un CSV (5 Mo et 100 000 lignes au plus), validé tout de suite, réponse 202 avec un `job_id` |
| `GET /jobs/{id}` et `/jobs/{id}/resultat` | propriétaire du job, admin | progression du job, puis le CSV des scores ; 404 pour le job d'un autre analyste |
| `GET /health` | public | le processus est vivant |
| `GET /ready` | public | 503 tant que le modèle n'est pas chargé |

**Bonus, la décision `confirmer`.** Entre 0,3 et 0,8, le transfert n'est ni accepté d'office ni bloqué : Go Pay
enverrait un code de confirmation par SMS. Les deux seuils viennent de `metadonnees.json` (`seuil` et
`seuil_confirmation`). Répartition sur les mois 10 à 12 (128 fraudes, 4 888 transferts honnêtes) :

| Zone | Score | Fraudes | Clients honnêtes |
|------|-------|---------|------------------|
| accepter | moins de 0,3 | 77 | 4 850 |
| confirmer | de 0,3 à 0,8 | 43 | 37 |
| bloquer | 0,8 et plus | 8 | 1 |

La zone `confirmer` fait vérifier 43 fraudes de plus pour 37 clients honnêtes dérangés par un SMS : 51 fraudes sur
128 sont arrêtées ou vérifiées au lieu de 8, et un seul client honnête est bloqué.

Si le dossier du modèle manque, l'API démarre quand même (les transferts continuent), mais `/ready` et les routes
de prédiction répondent 503. Le dossier se change avec la variable `GOPAY_MODELE`. Le seuil vient de
`metadonnees.json`, pas du code. Le notebook `notebooks/exploration_fraude.ipynb` (Google Colab) explore les données.

## Interface web

Une fois l'API lancée, l'interface s'ouvre sur http://127.0.0.1:8000 (redirection vers `/app/`).
Elle est faite en HTML, CSS et JavaScript sans dépendance, dans `src/gopay/static/`, et servie par FastAPI.

- **Connexion** : on se connecte avec un compte de démonstration. Les jetons sont gardés le temps de
  l'onglet et renouvelés automatiquement quand l'access token expire.
- **Guichet** (agent, admin) : l'agent choisit le client qu'il sert parmi ses wallets. Carte de solde
  (que l'on peut masquer), tuiles pour envoyer, payer, déposer, envoyer depuis l'étranger (EUR ou USD) et
  consulter l'historique filtré, activité récente. Après un envoi, le ticket de retrait affiche un QR code
  (et le code à 6 chiffres en secours) que l'on peut partager, et se met à jour en direct au moment du
  retrait.
- **Retraits** (agent, admin) : résumé du guichet, transferts reçus en direct (WebSocket, réservé aux
  agents) et validation d'un retrait. Le QR code du bénéficiaire se lit avec la caméra ou une photo.
- **Analyse** (analyste, admin) : nombre de wallets et de transactions, argent par région, liste des
  wallets, à partir de GraphQL.

Le QR code est produit par l'API (`GET /v1/transferts/{id}/qrcode`, en SVG, réservé à l'agent de
l'expéditeur) et contient `gopay://retrait?code=123456&tel=%2B221780000002`.

Pour voir le temps réel, ouvrez deux onglets connectés en `awa` : « Retraits » dans l'un (bouton
« Recevoir les alertes »), « Guichet » dans l'autre. La diaspora a besoin du service de change
(port 8001), et le contrôle anti-fraude de FraudCheck (port 50051).

Autres points d'accès : GraphiQL sur `/graphql`, WebSocket des agents sur
`ws://127.0.0.1:8000/ws/agents/{agent_id}?token=<access token>`, suivi SSE sur `/v1/transferts/{id}/suivi`.
Les transferts et les paiements exigent aussi les en-têtes `X-Wallet-Id` et `Idempotency-Key`.

## Vérifier

```bash
uv run ruff format .
uv run ruff check .
uv run mypy src entrainer.py attaque_bola.py agent_demo.py charge.py
uv run pytest          # 70 tests
```

Scripts de démonstration (l'API et, selon le cas, les autres services doivent tourner) :

| Script | Ce qu'il montre |
|--------|-----------------|
| `attaque_bola.py` | une agente parcourt les identifiants des wallets : 0 wallet lu depuis la correction BOLA |
| `essai_concurrence.py` | 20 transferts simultanés sur 10 000 FCFA : 9 réussis, solde 550 FCFA (R10) |
| `charge.py` | double envoi, transferts simultanés et diaspora contre l'API réelle, connecté en `awa` |
| `essai_graphql.py` | 100 transactions de 5 wallets : une seule lecture de wallets (DataLoader) |
| `essai_flux.py` | 100 transferts évalués par FraudCheck sur un flux gRPC bidirectionnel |
| `agent_demo.py` | l'agente `awa` connectée en WebSocket, qui affiche les alertes de transfert |

Les scripts qui appellent l'API se lancent avec `uv run --env-file .env python <script>`.

## Organisation du code

```
src/gopay/
  main.py           crée l'application, branche les routes et le limiteur de débit
  models.py         les objets métier stockés (Wallet, Transfert, Transaction, Utilisateur)
  schemas.py        ce que l'API accepte et renvoie (Pydantic)
  repository.py     le stockage en mémoire, la latence simulée, les verrous, les comptes et les jetons
  services.py       les règles métier R1 à R15, sans code HTTP
  securite.py       mots de passe Argon2id, jetons JWT, révocation, limitation de débit
  dependencies.py   les dépendances injectées avec Depends : jeton, compte, rôles
  errors.py         les erreurs métier et leur format Problem Details
  idempotence.py    le stock des Idempotency-Key (R9)
  change.py         le client du service de change
  graphql_api.py    l'API GraphQL en lecture seule (analyste, admin)
  static/           l'interface web (HTML, CSS, JavaScript)
  temps_reel.py     WebSocket des agents et suivi SSE
  webhooks.py       signature HMAC et envoi des webhooks
  qr_retrait.py     le QR code de retrait (SVG, avec segno)
  ml.py             le modèle de fraude en service : chargement, score, explication SHAP
  jobs.py           les traitements par lots et leur suivi
  fraude/           client et serveur FraudCheck (gRPC) ; fraud_pb2* est généré
  routers/          les routes REST, dont auth.py (connexion, comptes) et predictions.py (TD5)
entrainer.py                      entraîne et enregistre le modèle de fraude (TD5)
data/transactions_fetes.csv       le jeu de données du TD5
modeles/fraude-1.0.0/             le modèle versionné et ses métadonnées
notebooks/                        l'exploration des données (Google Colab)
protos/gopay/fraude/fraud.proto   le contrat gRPC
tests/test_api.py                 les tests des TD1 à TD3 (avec un admin de test)
tests/test_securite.py            les tests du TD4, avec de vrais jetons
tests/test_ml.py                  les tests du TD5, avec le vrai modèle chargé par lifespan
```

Pour régénérer le code gRPC après une modification du contrat :

```bash
uv run python -m grpc_tools.protoc -I protos --python_out=src --pyi_out=src --grpc_python_out=src protos/gopay/fraude/fraud.proto
```

## Règles métier

| Règle | Description |
|-------|-------------|
| R1 | Un transfert fait au moins 100 FCFA |
| R2 | Frais de 1 %, avec un minimum de 50 FCFA |
| R3 | Le wallet est débité du montant et des frais |
| R4 | Le solde doit couvrir le montant et les frais |
| R5 | Chaque transfert reçoit un code de retrait unique à 6 chiffres |
| R6 | Un code de retrait ne sert qu'une fois |
| R7 | Un paiement va d'un client vers un marchand, jamais vers soi-même |
| R8 | Arrondi au franc le plus proche, une moitié vers le haut |
| R9 | La même Idempotency-Key ne traite une requête qu'une seule fois |
| R10 | Un verrou par wallet : jamais de solde négatif, même en parallèle |
| R11 | Les transferts de la diaspora sont convertis en FCFA avant les frais |
| R12 | FraudCheck bloque un transfert à partir d'un score de 0,8 |
| R13 | FraudCheck injoignable : on accepte sous 50 000 FCFA, on refuse au-delà (503) |
| R14 | Les agents sont prévenus de chaque transfert, sans le code de retrait |
| R15 | Les marchands reçoivent un webhook signé (HMAC-SHA256) à chaque paiement |

## Note sur l'historique git

Le TD3 a été réalisé avant le TD2. Le code du TD2 a ensuite été intégré au code existant sans retirer
ce que le TD3 avait ajouté. Les tags `td2` et `td3` pointent donc tous les deux sur la version qui
contient les trois TD et passe 32 tests. L'interface web et le QR code ont été ajoutés ensuite.

Le TD4 suit l'ordre de l'audit : authentification et rôles, puis un commit « rouge » qui démontre la
faille BOLA (tests qui échouent), puis sa correction, puis la limitation de débit. Le tag `td4` contient
aussi l'interface web adaptée à la connexion, et la route `GET /v1/wallets` (les wallets de l'agent
connecté) dont elle a besoin.

Le TD5 compte 70 tests : 35 des TD1 à TD3 et de l'interface, 17 de sécurité, 18 du modèle (les 13 du TD,
l'exercice « un analyste ne lit pas le job d'un autre », le refus d'un fichier de plus de 5 Mo et 3 tests du bonus `confirmer`).
