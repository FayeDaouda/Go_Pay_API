# Go Pay API

API de transfert d'argent du wallet vers le cash, réalisée pendant les TD1 à TD4 du module
« Développement moderne avec Python (API) », Master 2 DATA-IA, ISM Dakar.

| Tag   | Contenu |
|-------|---------|
| `td1` | API REST : wallets, dépôts, transferts avec code de retrait, retraits, paiements marchands, historique paginé, erreurs au format Problem Details |
| `td2` | Idempotence, verrou par wallet, client de change résilient (délais, nouvelles tentatives, Retry-After), transferts de la diaspora, filtres de l'historique |
| `td3` | GraphQL avec DataLoader, service anti-fraude FraudCheck en gRPC, alertes WebSocket, suivi SSE, webhooks signés vers les marchands |
| `td4` | Connexion avec jetons JWT (access et refresh), rôles agent, analyste et admin, faille BOLA démontrée puis corrigée, limitation à 5 connexions par minute ; interface web avec écran de connexion |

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
uv run mypy src attaque_bola.py agent_demo.py charge.py
uv run pytest          # 52 tests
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
  fraude/           client et serveur FraudCheck (gRPC) ; fraud_pb2* est généré
  routers/          les routes REST, dont auth.py (connexion, comptes)
protos/gopay/fraude/fraud.proto   le contrat gRPC
tests/test_api.py                 les tests des TD1 à TD3 (avec un admin de test)
tests/test_securite.py            les tests du TD4, avec de vrais jetons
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
connecté) dont elle a besoin. 52 tests : 35 des TD1 à TD3 et de l'interface, 17 de sécurité.
