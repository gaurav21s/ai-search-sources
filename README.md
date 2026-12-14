# ai-search-sources

Does ranking in Google's top 10 get a page cited by ChatGPT or Google AI Mode? This repo asks 30 fixed developer questions to both AI engines, pulls Google's top 10 for each one, and compares the cited domains with the ranked ones.

Results from the run on December 6, 2026, from the US:

| | ChatGPT | Google AI Mode |
|---|---|---|
| Cited domains also in Google's top 10 | 15 of 128 (12%) | 28 of 91 (31%) |
| Questions with zero overlap | 18 of 30 | 12 of 30 |
| Google's #1 domain cited | 3 of 30 | 6 of 30 |

The two engines shared no cited domain on 19 of 30 questions. ChatGPT never cited reddit.com, medium.com, youtube.com or dev.to, even though Reddit sat in Google's top 10 for 20 of the questions. Full numbers are in `results/summary.json` and `results/per_prompt.csv`.

## How it works

- `prompts.json` holds the 30 prompts in four groups (best, how, what, compare). The 10 ids in `repeat_ids` run three times on ChatGPT to measure drift.
- `collect.py` sends the prompts to Bright Data's ChatGPT and Google AI Mode scrapers through the Web Scraper API, and fetches Google's top 10 through the SERP API. Raw responses go to `raw/`.
- `fast_aimode.py` is the fallback I used when the AI Mode batch job stalled. It sends one synchronous request per prompt, 10 at a time, and retries empty SERP results.
- `analyze.py` reduces every URL to its domain, compares the sets per question and writes `results/`.

Domains are compared, not full URLs, because Google returns many organic links as `google.com/goto` redirects. For those, the script takes the domain from `display_link`, or maps the platform name (Reddit, YouTube, Medium) to its domain. AI Mode citations that are redirects are left out.

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env   # add your Bright Data API token and SERP zone name
python collect.py --dry   # one prompt per source, to check the response shapes
python collect.py         # full run
python analyze.py
```

To check the numbers without an API key, run `python analyze.py` on the files already in `raw/`.

## Things that tripped me up

- `country` must be uppercase. `"us"` fails validation with "Selected country is not available".
- The snapshot download can answer `{"status": "building"}` after `/progress` already says `ready`. `collect.py` retries until it gets a list.
- `web_search_triggered` was false on 10 ChatGPT answers that still cited live pages. Count the citations instead of trusting the flag.
- The `model` field came back empty on every ChatGPT record.
- The AI Mode batch for 30 prompts was still running after 80 minutes. One request per prompt finished, with one prompt needing a retry after 45 minutes.
- The SERP API returned empty organic results for 4 queries on the first pass. Retries filled them.

## Data notes

`raw/chatgpt.json` and `raw/aimode.json` have the HTML fields (`answer_html`, `response_raw`, `answer_section_html`) removed to keep the files small. Answer text, markdown, citations and search sources are intact, and `analyze.py` gives the same results on the trimmed files.

## Limits

30 prompts on AI engineering and developer tools, from one country, on one day. Only 10 prompts were repeated. Domain matching counts a cited docs page and a ranked blog post on the same domain as a match. Treat it as a method you can rerun on your own questions, not a general law.
