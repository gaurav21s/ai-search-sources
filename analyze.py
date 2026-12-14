"""Compute citation overlap and source mix from raw/ and write results/.

Usage:
    python analyze.py          # full run files
    python analyze.py --dry    # dry run files
"""
import argparse
import csv
import json
import statistics
from collections import Counter
from itertools import combinations
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

ROOT = Path(__file__).parent
RAW, OUT = ROOT / "raw", ROOT / "results"

# Domain types for the "who gets cited" table. Anything unmatched counts as "other site".
DOMAIN_TYPES = [
    ("community", ("reddit.com", "stackoverflow.com", "stackexchange.com", "news.ycombinator.com",
                   "dev.to", "quora.com", "community.", "discuss.", "forum")),
    ("video", ("youtube.com", "youtu.be")),
    ("code host", ("github.com", "gitlab.com", "huggingface.co")),
    ("blog platform", ("medium.com", "substack.com", "towardsdatascience.com", "hashnode", "freecodecamp.org")),
    ("reference", ("wikipedia.org", "ibm.com", "aws.amazon.com", "cloud.google.com", "learn.microsoft.com",
                   "geeksforgeeks.org", "arxiv.org")),
    ("docs", ("docs.", "readthedocs", "documentation", "developer.", "developers.")),
]
TRACKING = ("utm_", "ref", "srsltid")


def norm_domain(url: str) -> str:
    host = urlparse(url).netloc.lower().split(":")[0]
    for prefix in ("www.", "m."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


def norm_url(url: str) -> str:
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(TRACKING)]
    path = parts.path.rstrip("/")
    return urlunparse(("", norm_domain(url), path, "", urlencode(query), ""))


PLATFORMS = {"reddit": "reddit.com", "medium": "medium.com", "youtube": "youtube.com", "github": "github.com",
             "stack overflow": "stackoverflow.com", "linkedin": "linkedin.com", "x (formerly twitter)": "x.com",
             "quora": "quora.com", "dev community": "dev.to", "hacker news": "news.ycombinator.com",
             "substack": "substack.com", "facebook": "facebook.com", "instagram": "instagram.com"}


def google_domain(item: dict) -> str | None:
    """Google masks many organic links as google.com/goto redirects. Recover the domain from
    the real link, else display_link, else the platform name in `source`."""
    link = item.get("link") or ""
    if link.startswith("http") and "google.com/goto" not in link:
        return norm_domain(link)
    display = (item.get("display_link") or "").split(" ")[0]
    if display.startswith("http"):
        return norm_domain(display)
    platform = (item.get("source") or "").split("·")[0].strip().lower()
    return PLATFORMS.get(platform)


def domain_type(domain: str) -> str:
    for label, needles in DOMAIN_TYPES:
        if any(n in domain for n in needles):
            return label
    return "other site"


def urls_from(items) -> list[str]:
    out = []
    for item in items or []:
        url = item.get("url") if isinstance(item, dict) else item
        # google.com/goto links are masked redirects; the real site is unknown, so skip them.
        if isinstance(url, str) and url.startswith("http") and "google.com/goto" not in url:
            out.append(url)
    return out


def jaccard(a: set, b: set) -> float | None:
    return len(a & b) / len(a | b) if (a or b) else None


def share_in(cited: list[str], pool: set, key) -> tuple[int, int]:
    keys = {key(u) for u in cited}
    return len(keys & pool), len(keys)


def mean(values):
    values = [v for v in values if v is not None]
    return round(statistics.mean(values), 3) if values else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true")
    args = parser.parse_args()
    sfx = "_dry" if args.dry else ""

    cfg = json.loads((ROOT / "prompts.json").read_text())
    prompts = {p["id"]: p for p in cfg["prompts"]}
    index_map = {int(k): v for k, v in json.loads((RAW / f"index_map{sfx}.json").read_text()).items()}
    chatgpt_raw = json.loads((RAW / f"chatgpt{sfx}.json").read_text())
    aimode_raw = json.loads((RAW / f"aimode{sfx}.json").read_text())
    serp_raw = {int(k): v for k, v in json.loads((RAW / f"serp{sfx}.json").read_text()).items()}

    chatgpt, aimode, errors = {}, {}, []
    for rec in chatgpt_raw + aimode_raw:
        idx = rec.get("index") or (rec.get("input") or {}).get("index")
        if idx is None or int(idx) not in index_map:
            errors.append({"reason": "no index", "record": {k: rec.get(k) for k in ("error", "error_code", "prompt")}})
            continue
        source, pid, run = index_map[int(idx)]
        if rec.get("error") or rec.get("error_code"):
            errors.append({"source": source, "prompt_id": pid, "run": run, "error": rec.get("error") or rec.get("error_code")})
            continue
        (chatgpt if source == "chatgpt" else aimode)[(pid, run)] = rec

    rows, chatgpt_domains, aimode_domains, google_domains = [], Counter(), Counter(), Counter()
    unresolved_google = []
    for pid, p in prompts.items():
        if pid not in serp_raw:
            continue
        organic = (serp_raw[pid] or {}).get("organic") or []
        resolved = [(o, google_domain(o)) for o in organic[:10]]
        unresolved_google += [{"prompt_id": pid, "rank": o.get("rank"), "source": o.get("source")}
                              for o, d in resolved if not d]
        top_domains = [d for _, d in resolved if d]
        g_domains = set(top_domains)
        google_domains.update(g_domains)

        c = chatgpt.get((pid, 0))
        a = aimode.get((pid, 0))
        c_urls = urls_from(c.get("citations")) if c else []
        a_all = (a.get("citations") or []) if a else []
        a_urls = urls_from(a_all)
        a_cited_urls = urls_from([x for x in a_all if isinstance(x, dict) and x.get("cited")])
        chatgpt_domains.update({norm_domain(u) for u in c_urls})
        aimode_domains.update({norm_domain(u) for u in a_urls})

        c_dom_hit, c_dom_n = share_in(c_urls, g_domains, norm_domain)
        a_dom_hit, a_dom_n = share_in(a_urls, g_domains, norm_domain)
        top1 = top_domains[0] if top_domains else None
        rows.append({
            "prompt_id": pid, "category": p["category"], "prompt": p["text"],
            "google_results": len(organic[:10]), "google_domains": len(g_domains),
            "chatgpt_ok": c is not None, "chatgpt_search_flag": (c or {}).get("web_search_triggered"),
            "chatgpt_citations": len({norm_url(u) for u in c_urls}),
            "chatgpt_domains": c_dom_n, "chatgpt_domain_in_google": c_dom_hit,
            "aimode_ok": a is not None, "aimode_sources": len({norm_url(u) for u in a_urls}),
            "aimode_cited_flag": len({norm_url(u) for u in a_cited_urls}),
            "aimode_domains": a_dom_n, "aimode_domain_in_google": a_dom_hit,
            "google_top1_cited_by_chatgpt": bool(top1 and top1 in {norm_domain(u) for u in c_urls}),
            "google_top1_cited_by_aimode": bool(top1 and top1 in {norm_domain(u) for u in a_urls}),
            "chatgpt_vs_aimode_domain_jaccard": jaccard({norm_domain(u) for u in c_urls}, {norm_domain(u) for u in a_urls}),
        })

    def pooled(hit_key, n_key, subset):
        n = sum(r[n_key] for r in subset)
        return {"hits": sum(r[hit_key] for r in subset), "total": n,
                "share": round(sum(r[hit_key] for r in subset) / n, 3) if n else None}

    c_rows = [r for r in rows if r["chatgpt_ok"]]
    c_cited = [r for r in c_rows if r["chatgpt_citations"] > 0]
    a_rows = [r for r in rows if r["aimode_ok"]]
    summary = {
        "prompts_with_google": len(rows),
        "google_results_total": sum(r["google_results"] for r in rows),
        "google_results_unresolved": len(unresolved_google),
        "chatgpt_records_ok": len(c_rows), "aimode_records_ok": len(a_rows), "errors": len(errors),
        "chatgpt_search_flag_true": sum(1 for r in c_rows if r["chatgpt_search_flag"]),
        "chatgpt_with_citations": len(c_cited),
        "chatgpt_flag_false_but_cited": sum(1 for r in c_cited if not r["chatgpt_search_flag"]),
        "chatgpt_citations_mean_when_cited": mean([r["chatgpt_citations"] for r in c_cited]),
        "chatgpt_domains_mean_when_cited": mean([r["chatgpt_domains"] for r in c_cited]),
        "aimode_with_sources": sum(1 for r in a_rows if r["aimode_sources"] > 0),
        "aimode_sources_mean": mean([r["aimode_sources"] for r in a_rows]),
        "aimode_domains_mean": mean([r["aimode_domains"] for r in a_rows]),
        "chatgpt_domain_overlap": pooled("chatgpt_domain_in_google", "chatgpt_domains", c_rows),
        "aimode_domain_overlap": pooled("aimode_domain_in_google", "aimode_domains", a_rows),
        "chatgpt_prompts_with_zero_google_overlap": sum(1 for r in c_cited if r["chatgpt_domain_in_google"] == 0),
        "aimode_prompts_with_zero_google_overlap": sum(1 for r in a_rows if r["aimode_sources"] and r["aimode_domain_in_google"] == 0),
        "google_top1_cited_by_chatgpt": sum(r["google_top1_cited_by_chatgpt"] for r in c_rows),
        "google_top1_cited_by_aimode": sum(r["google_top1_cited_by_aimode"] for r in a_rows),
        "chatgpt_vs_aimode_domain_jaccard_mean": mean([r["chatgpt_vs_aimode_domain_jaccard"] for r in rows
                                                        if r["chatgpt_ok"] and r["aimode_ok"]]),
        "by_category": {},
    }
    for cat in sorted({r["category"] for r in rows}):
        sub_c = [r for r in c_rows if r["category"] == cat]
        sub_a = [r for r in a_rows if r["category"] == cat]
        summary["by_category"][cat] = {
            "prompts": len([r for r in rows if r["category"] == cat]),
            "chatgpt_with_citations": sum(1 for r in sub_c if r["chatgpt_citations"] > 0),
            "chatgpt_domain_overlap": pooled("chatgpt_domain_in_google", "chatgpt_domains", sub_c)["share"],
            "aimode_domain_overlap": pooled("aimode_domain_in_google", "aimode_domains", sub_a)["share"],
        }

    def type_mix(counter: Counter) -> dict:
        mix = Counter()
        for dom, n in counter.items():
            mix[domain_type(dom)] += n
        total = sum(mix.values())
        return {k: {"count": v, "share": round(v / total, 3)} for k, v in mix.most_common()} if total else {}

    summary["domain_types"] = {"chatgpt": type_mix(chatgpt_domains), "aimode": type_mix(aimode_domains),
                               "google_top10": type_mix(google_domains)}
    summary["top_domains"] = {"chatgpt": chatgpt_domains.most_common(15), "aimode": aimode_domains.most_common(15),
                              "google_top10": google_domains.most_common(15)}

    # Run-to-run variance on the repeated ChatGPT prompts.
    variance = []
    for pid in cfg["repeat_ids"]:
        runs = [chatgpt[(pid, r)] for r in range(3) if (pid, r) in chatgpt]
        if len(runs) < 2:
            continue
        doms = [{norm_domain(u) for u in urls_from(r.get("citations"))} for r in runs]
        variance.append({
            "prompt_id": pid, "runs": len(runs),
            "searched": [bool(urls_from(r.get("citations"))) for r in runs],
            "citations": [len(d) for d in doms],
            "pairwise_domain_jaccard": mean([jaccard(x, y) for x, y in combinations(doms, 2)]),
        })
    summary["chatgpt_repeat_variance"] = {
        "prompts": len(variance),
        "cited_vs_not_consistent": sum(1 for v in variance if len(set(v["searched"])) == 1),
        "mean_pairwise_domain_jaccard": mean([v["pairwise_domain_jaccard"] for v in variance]),
        "detail": variance,
    }

    OUT.mkdir(exist_ok=True)
    (OUT / f"summary{sfx}.json").write_text(json.dumps(summary, indent=2))
    (OUT / f"errors{sfx}.json").write_text(json.dumps(errors, indent=2))
    if rows:
        with open(OUT / f"per_prompt{sfx}.csv", "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    print(json.dumps({k: v for k, v in summary.items() if k not in ("top_domains", "chatgpt_repeat_variance")}, indent=2))
    print("errors:", len(errors))


if __name__ == "__main__":
    main()
