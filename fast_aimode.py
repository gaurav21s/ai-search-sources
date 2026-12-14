"""Fallback for slow batch jobs: one synchronous AI Mode request per prompt, 10 in parallel.
Also retries Google top 10 for prompts whose SERP result came back empty."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import collect

env = collect.load_env()
TOKEN, ZONE = env["BRIGHTDATA_API_TOKEN"], env["SERP_ZONE"]
cfg = json.loads((collect.ROOT / "prompts.json").read_text())
index_map = {int(k): v for k, v in json.loads((collect.RAW / "index_map.json").read_text()).items()}
aimode_idx = {pid: idx for idx, (src, pid, _) in index_map.items() if src == "aimode"}


def one(p: dict):
    inp = {"url": f"https://www.google.com/search?udm=50&q={collect.quote_plus(p['text'])}",
           "prompt": p["text"], "country": "US", "hl": "en", "index": aimode_idx[p["id"]]}
    for attempt in range(3):
        try:
            r = requests.post(f"{collect.SCRAPER_HOST}/datasets/v3/scrape",
                              params={"dataset_id": collect.AIMODE_DATASET, "format": "json"},
                              headers=collect.headers(TOKEN), json={"input": [inp]}, timeout=180)
            if r.status_code == 202:
                return collect.wait_and_download(TOKEN, r.json()["snapshot_id"], f"aimode-{p['id']}")
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, list) else [data]
        except Exception as err:  # noqa: BLE001  retry on any transport or API error
            print(f"prompt {p['id']} attempt {attempt + 1} failed: {err}", flush=True)
            time.sleep(5)
    return [{"index": inp["index"], "error": "failed after 3 attempts"}]


with ThreadPoolExecutor(max_workers=10) as pool:
    results = list(pool.map(one, cfg["prompts"]))
records = [rec for batch in results for rec in batch]
(collect.RAW / "aimode.json").write_text(json.dumps(records, indent=2))
print("aimode records:", len(records), "errors:", sum(1 for r in records if r.get("error")), flush=True)

serp = json.loads((collect.RAW / "serp.json").read_text())
for p in cfg["prompts"]:
    if not serp.get(str(p["id"]), {}).get("organic"):
        for attempt in range(3):
            data = collect.google_top10(TOKEN, ZONE, p["text"], cfg["country"])
            if data.get("organic"):
                break
            time.sleep(3)
        serp[str(p["id"])] = data
        print(f"serp retry prompt {p['id']}: {len(data.get('organic', []))} organic", flush=True)
(collect.RAW / "serp.json").write_text(json.dumps(serp, indent=2))
