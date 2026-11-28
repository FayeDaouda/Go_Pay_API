"""Un agent de DÉMONSTRATION : se connecte en WebSocket et affiche les alertes reçues.

Lancement (l'API doit tourner avec les comptes de démonstration) : uv run --env-file .env python agent_demo.py
(GOPAY_API permet de viser un autre port, par exemple GOPAY_API=http://127.0.0.1:8010.)
"""

import asyncio
import json
import os

import httpx
import websockets

API = os.environ.get("GOPAY_API", "http://127.0.0.1:8000")


async def ecouter(login: str) -> None:
    """Se connecte comme agent et affiche les alertes reçues."""
    # TD4 : d'abord un jeton, puis le canal de CET agent, avec le jeton dans l'URL.
    async with httpx.AsyncClient(base_url=API) as http:
        r = await http.post("/auth/token", data={"username": login, "password": os.environ["GOPAY_MDP_DEMO"]})
        jeton = r.raise_for_status().json()["access_token"]
        moi = (await http.get("/v1/moi", headers={"Authorization": f"Bearer {jeton}"})).json()
    adresse_ws = API.replace("http", "ws", 1)
    async with websockets.connect(f"{adresse_ws}/ws/agents/{moi['id']}?token={jeton}") as ws:
        print(f"Agent {login} (id {moi['id']}) connecté, en attente d'alertes (Ctrl + C pour quitter)")
        async for message in ws:
            print("Alerte reçue :", json.loads(message))


asyncio.run(ecouter("awa"))
