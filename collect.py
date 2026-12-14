"""Collect ChatGPT answers, Google AI Mode answers and Google top 10 for a fixed prompt set.

ChatGPT and AI Mode go through Bright Data's Web Scraper API (async trigger, poll, download).
Google top 10 goes through the SERP API.

Usage:
    python collect.py --dry     # 1 prompt per source, to check response shapes
    python collect.py           # full run (about 110 records)

Secrets come from .env: BRIGHTDATA_API_TOKEN, SERP_ZONE. Nothing secret is printed or saved.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus

import requests

ROOT = Path(__file__).parent
RAW = ROOT / "raw"
SCRAPER_HOST = "https://api.brightdata.com"
SERP_HOST = "https://ub.api.brightdata.com"  # SERP and Web Unlocker host since Dec 4, 2026
CHATGPT_DATASET = "gd_m7aof0k82r803d5bjm"
AIMODE_DATASET = "gd_mcswdt6z2elth3zqr2"
POLL_SECONDS = 15
MAX_WAIT_SECONDS = 45 * 60


def load_env() -> dict:
    env_path = ROOT / ".env"
    if not env_path.exists():
        sys.exit("Missing .env. Copy .env.example to .env and fill it in.")
    env = {}
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("BRIGHTDATA_API_TOKEN", "SERP_ZONE"):
        if not env.get(key):
            sys.exit(f"{key} is empty in .env")
    return env


def headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def build_inputs(cfg: dict, dry: bool) -> tuple[list, list, dict]:
    """Return ChatGPT inputs, AI Mode inputs and an index map {index: [source, prompt_id, run]}."""
    prompts = cfg["prompts"][:1] if dry else cfg["prompts"]
    repeat_ids = set() if dry else set(cfg["repeat_ids"])
    chatgpt, aimode, index_map = [], [], {}
    idx = 1
    for p in prompts:
        runs = 3 if p["id"] in repeat_ids else 1
        for run in range(runs):
            chatgpt.append({"url": "https://chatgpt.com/", "prompt": p["text"],
                            "country": cfg["country"].upper(), "web_search": True, "index": idx})
            index_map[idx] = ["chatgpt", p["id"], run]
            idx += 1
    for p in prompts:
        aimode.append({"url": f"https://www.google.com/search?udm=50&q={quote_plus(p['text'])}",
                       "prompt": p["text"], "country": cfg["country"].upper(), "hl": "en", "index": idx})
        index_map[idx] = ["aimode", p["id"], 0]
        idx += 1
    return chatgpt, aimode, index_map


def trigger(token: str, dataset: str, inputs: list) -> str:
    resp = requests.post(f"{SCRAPER_HOST}/datasets/v3/trigger",
                         params={"dataset_id": dataset, "include_errors": "true", "format": "json"},
                         headers=headers(token), json={"input": inputs}, timeout=60)
    resp.raise_for_status()
    return resp.json()["snapshot_id"]


def wait_and_download(token: str, snapshot_id: str, label: str) -> list:
    start = time.time()
    while True:
        resp = requests.get(f"{SCRAPER_HOST}/datasets/v3/progress/{snapshot_id}",
                            headers=headers(token), timeout=60)
        resp.raise_for_status()
        status = resp.json().get("status")
        print(f"[{label}] {snapshot_id} status={status} after {int(time.time() - start)}s", flush=True)
        if status == "ready":
            break
        if status in ("failed", "canceled"):
            raise RuntimeError(f"{label} job {status}: {resp.json()}")
        if time.time() - start > MAX_WAIT_SECONDS:
            raise TimeoutError(f"{label} job not ready after {MAX_WAIT_SECONDS}s")
        time.sleep(POLL_SECONDS)
    return download(token, snapshot_id, label)


def download(token: str, snapshot_id: str, label: str) -> list:
    # "ready" can arrive before the file is built; the API then answers {"status": "building"}.
    for _ in range(40):
        resp = requests.get(f"{SCRAPER_HOST}/datasets/v3/snapshot/{snapshot_id}",
                            params={"format": "json"}, headers=headers(token), timeout=300)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return data
        print(f"[{label}] snapshot not downloadable yet: {data}", flush=True)
        time.sleep(30)
    raise TimeoutError(f"{label} snapshot never became downloadable")


def google_top10(token: str, zone: str, query: str, country: str) -> dict:
    url = f"https://www.google.com/search?q={quote_plus(query)}&hl=en&gl={country}&num=10&brd_json=1"
    resp = requests.post(f"{SERP_HOST}/request", headers=headers(token),
                         json={"zone": zone, "url": url, "format": "json"}, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    # Some zones wrap the parsed result in {"status_code", "headers", "body"} with body as a JSON string.
    if "organic" not in data and isinstance(data.get("body"), str):
        try:
            data = json.loads(data["body"])
        except json.JSONDecodeError:
            pass
    return data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true", help="one prompt per source")
    args = parser.parse_args()

    env = load_env()
    token, zone = env["BRIGHTDATA_API_TOKEN"], env["SERP_ZONE"]
    cfg = json.loads((ROOT / "prompts.json").read_text())
    suffix = "_dry" if args.dry else ""
    RAW.mkdir(exist_ok=True)

    chatgpt_inputs, aimode_inputs, index_map = build_inputs(cfg, args.dry)
    (RAW / f"index_map{suffix}.json").write_text(json.dumps(index_map, indent=2))
    print(f"ChatGPT inputs: {len(chatgpt_inputs)}, AI Mode inputs: {len(aimode_inputs)}, "
          f"SERP queries: {len(aimode_inputs)}")

    # Google top 10 first: it is synchronous and cheap, and fails fast on a bad zone name.
    serp = {}
    prompts = cfg["prompts"][:1] if args.dry else cfg["prompts"]
    for p in prompts:
        try:
            serp[p["id"]] = google_top10(token, zone, p["text"], cfg["country"])
            n = len(serp[p["id"]].get("organic", []))
            print(f"[serp] prompt {p['id']}: {n} organic results")
        except requests.HTTPError as err:
            serp[p["id"]] = {"error": str(err)}
            print(f"[serp] prompt {p['id']}: ERROR {err}")
    (RAW / f"serp{suffix}.json").write_text(json.dumps(serp, indent=2))

    chatgpt_snap = trigger(token, CHATGPT_DATASET, chatgpt_inputs)
    aimode_snap = trigger(token, AIMODE_DATASET, aimode_inputs)
    (RAW / f"snapshots{suffix}.json").write_text(json.dumps(
        {"chatgpt": chatgpt_snap, "aimode": aimode_snap, "triggered_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=2))

    chatgpt = wait_and_download(token, chatgpt_snap, "chatgpt")
    (RAW / f"chatgpt{suffix}.json").write_text(json.dumps(chatgpt, indent=2))
    aimode = wait_and_download(token, aimode_snap, "aimode")
    (RAW / f"aimode{suffix}.json").write_text(json.dumps(aimode, indent=2))
    print(f"Saved {len(chatgpt)} ChatGPT records, {len(aimode)} AI Mode records, {len(serp)} SERP results to raw/")


if __name__ == "__main__":
    main()
