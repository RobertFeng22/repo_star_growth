# repo_star_growth

A zero-dependency CLI that fetches the **star growth trajectory** of any public
GitHub repository. Point it at `owner/repo`, get back a time series of stars
per day (or week/month), an ASCII chart, a CSV/JSON dump, and optionally a PNG.

```
Star growth for torvalds/linux (day buckets, last 365 days)

 195,123 |                                                        #
         |                                                     |##
         |                                              |###### |
         |                                       |######
         |                                |######
         |                         |######
         |                  |######
         |           |######
         |    |######
 180,210 |####
         +------------------------------------------------------------
           2025-04-23                                       2026-04-23

Repo:          torvalds/linux
Total stars:   195,123
Window:        2025-04-23 to 2026-04-23 (365 days)
Stars gained:  14,913
Avg per day:   40.9
Peak day:      2025-11-02 (+312)
```

## Features

- Pulls per-star timestamps from GitHub's `stargazers` API (the
  `application/vnd.github.v3.star+json` media type).
- **Skips ahead** to the requested window with a binary search over pagination,
  so fetching "last year" on a 100k-star repo is cheap.
- Outputs **text chart**, **CSV**, or **JSON**.
- Optional **PNG** chart (requires `matplotlib`).
- **Day / week / month** bucketing.
- No third-party dependencies for the default text/CSV/JSON modes — just Python
  3.10+ stdlib.

## Install

Clone and you're done:

```bash
git clone https://github.com/robertfeng22/repo_star_growth.git
cd repo_star_growth
python3 star_history.py --help
```

For PNG output:

```bash
pip install matplotlib
```

## Authentication

Unauthenticated GitHub requests are capped at 60/hour, which runs out fast on
popular repos. Set a personal access token to raise it to 5,000/hour:

```bash
export GITHUB_TOKEN=ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

Any classic PAT works (no scopes needed for public repos); a fine-grained token
only needs **public repositories: read**.

## Usage

```bash
# Past year, ASCII chart + summary
python3 star_history.py facebook/react

# Past 90 days, CSV to stdout
python3 star_history.py facebook/react --days 90 --format csv

# Weekly buckets to a JSON file
python3 star_history.py facebook/react --bucket week --format json --out react.json

# PNG chart
python3 star_history.py facebook/react --png react.png

# Full history (as much as the API will return)
python3 star_history.py facebook/react --days 0 --format csv --out react_all.csv

# GitHub URLs work too
python3 star_history.py https://github.com/facebook/react
```

### Flags

| Flag            | Default              | Description                                      |
| --------------- | -------------------- | ------------------------------------------------ |
| `repo`          | —                    | `owner/repo` or a GitHub URL                     |
| `--days N`      | `365`                | Trailing window size. `0` = all-time.            |
| `--bucket`      | `day`                | `day`, `week`, or `month`                        |
| `--format`      | `text`               | `text`, `csv`, or `json`                         |
| `--out PATH`    | stdout               | Write the series to a file                       |
| `--png PATH`    | —                    | Also write a PNG chart (needs `matplotlib`)      |
| `--token`       | `$GITHUB_TOKEN`      | GitHub PAT for higher rate limits                |
| `--no-progress` | off                  | Silence the pagination progress on stderr        |

## Output schema

**CSV** columns / **JSON** `series[]` objects:

| Field              | Type    | Description                                                  |
| ------------------ | ------- | ------------------------------------------------------------ |
| `date`             | string  | `YYYY-MM-DD`, the first day of the bucket                    |
| `new_stars`        | integer | Stars gained during the bucket                               |
| `cumulative_stars` | integer | Running total including everything up to the end of the bucket |

`cumulative_stars` is calibrated to the repo's actual star count, not just the
window — so a 1-year window still starts at the correct baseline.

## Limitations

- GitHub's stargazers endpoint only paginates the **first 40,000** stars of a
  repo. For older-than-40k-stars repos, the absolute baseline of
  `cumulative_stars` at the start of the window is still accurate (it's
  computed from the repo's total star count), but all-time mode (`--days 0`)
  cannot recover the missing early-era timestamps.
- Star timestamps are in **UTC**; buckets use UTC boundaries.
- The API returns a star event per user. Unstarring isn't exposed, so the curve
  is monotonically non-decreasing by construction.

## License

MIT.
