#!/usr/bin/env python3
"""Fetch the star growth trajectory of any GitHub repository.

Pulls stargazer timestamps from the GitHub API, buckets them by day/week/month,
and emits the time series as CSV/JSON plus an ASCII chart (and optional PNG).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Iterable
from urllib import error, parse, request

API_BASE = "https://api.github.com"
PER_PAGE = 100
STAR_ACCEPT = "application/vnd.github.v3.star+json"
GH_API_STAR_CAP = 40_000  # GitHub only paginates the first 40k stargazers


class GitHubError(RuntimeError):
    pass


def gh_request(url: str, token: str | None, accept: str = "application/vnd.github+json"):
    req = request.Request(url)
    req.add_header("Accept", accept)
    req.add_header("User-Agent", "star-history-tool")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with request.urlopen(req) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else None, dict(resp.headers)
    except error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        if e.code == 403 and "rate limit" in detail.lower():
            raise GitHubError(
                "GitHub rate limit hit. Set GITHUB_TOKEN (a classic or fine-grained PAT "
                "with public_repo scope) to raise the limit from 60/hr to 5000/hr."
            ) from e
        raise GitHubError(f"HTTP {e.code} from {url}: {detail}") from e
    except error.URLError as e:
        raise GitHubError(f"Network error for {url}: {e}") from e


def parse_repo(spec: str) -> tuple[str, str]:
    spec = spec.strip()
    if spec.startswith(("http://", "https://")):
        parts = parse.urlparse(spec).path.strip("/").split("/")
    else:
        parts = spec.strip("/").split("/")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError(f"Expected 'owner/repo' or a GitHub URL, got: {spec!r}")
    return parts[0], parts[1].removesuffix(".git")


def get_repo_info(owner: str, repo: str, token: str | None) -> dict:
    data, _ = gh_request(f"{API_BASE}/repos/{owner}/{repo}", token)
    if not isinstance(data, dict):
        raise GitHubError(f"Unexpected response for {owner}/{repo}")
    return data


def _parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _fetch_page(owner: str, repo: str, page: int, token: str | None) -> list[dict]:
    url = (
        f"{API_BASE}/repos/{owner}/{repo}/stargazers"
        f"?per_page={PER_PAGE}&page={page}"
    )
    data, _ = gh_request(url, token, accept=STAR_ACCEPT)
    return data or []


def _binary_search_page(
    owner: str, repo: str, since: datetime, last_page: int, token: str | None
) -> int:
    """Return the first page whose newest entry is >= `since`.

    Stargazers are returned oldest-first, so this lets us skip ahead when only
    a recent window is requested.
    """
    lo, hi = 1, last_page
    while lo < hi:
        mid = (lo + hi) // 2
        page = _fetch_page(owner, repo, mid, token)
        if not page:
            hi = mid
            continue
        last_ts = _parse_ts(page[-1]["starred_at"])
        if last_ts < since:
            lo = mid + 1
        else:
            hi = mid
    return max(1, lo)


def fetch_star_timestamps(
    owner: str,
    repo: str,
    token: str | None,
    since: datetime | None,
    progress: bool = True,
) -> tuple[dict, list[datetime]]:
    info = get_repo_info(owner, repo, token)
    total = int(info.get("stargazers_count", 0))
    if total == 0:
        return info, []

    effective_total = min(total, GH_API_STAR_CAP)
    last_page = max(1, (effective_total + PER_PAGE - 1) // PER_PAGE)
    if total > GH_API_STAR_CAP:
        sys.stderr.write(
            f"Note: {owner}/{repo} has {total:,} stars but the GitHub API only "
            f"paginates the first {GH_API_STAR_CAP:,}. Older stars beyond that "
            "cap cannot be retrieved.\n"
        )

    start_page = 1
    if since is not None:
        start_page = _binary_search_page(owner, repo, since, last_page, token)

    stamps: list[datetime] = []
    for page in range(start_page, last_page + 1):
        entries = _fetch_page(owner, repo, page, token)
        if not entries:
            break
        for entry in entries:
            ts = _parse_ts(entry["starred_at"])
            if since is None or ts >= since:
                stamps.append(ts)
        if progress:
            sys.stderr.write(
                f"  fetched page {page}/{last_page} ({len(stamps):,} stars in window)\r"
            )
    if progress:
        sys.stderr.write("\n")
    stamps.sort()
    return info, stamps


def _bucket_key(ts: datetime, bucket: str) -> datetime:
    ts = ts.astimezone(timezone.utc)
    if bucket == "day":
        return ts.replace(hour=0, minute=0, second=0, microsecond=0)
    if bucket == "week":
        day = ts.replace(hour=0, minute=0, second=0, microsecond=0)
        return day - timedelta(days=day.weekday())  # Monday
    if bucket == "month":
        return ts.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    raise ValueError(f"Unknown bucket: {bucket}")


def _iter_buckets(start: datetime, end: datetime, bucket: str) -> Iterable[datetime]:
    cur = _bucket_key(start, bucket)
    end = _bucket_key(end, bucket)
    while cur <= end:
        yield cur
        if bucket == "day":
            cur = cur + timedelta(days=1)
        elif bucket == "week":
            cur = cur + timedelta(days=7)
        else:  # month
            year, month = cur.year, cur.month + 1
            if month == 13:
                year, month = year + 1, 1
            cur = cur.replace(year=year, month=month)


def build_timeseries(
    stamps: list[datetime],
    bucket: str,
    starting_total: int,
    window_start: datetime,
    window_end: datetime,
) -> list[dict]:
    """Return [{date, new_stars, cumulative_stars}, ...] across the window.

    `starting_total` is the cumulative star count right before `window_start`
    so cumulative values reflect the repo's true total, not just the window.
    """
    counts: dict[datetime, int] = {}
    for ts in stamps:
        key = _bucket_key(ts, bucket)
        counts[key] = counts.get(key, 0) + 1

    rows = []
    cumulative = starting_total
    for key in _iter_buckets(window_start, window_end, bucket):
        new = counts.get(key, 0)
        cumulative += new
        rows.append(
            {
                "date": key.date().isoformat(),
                "new_stars": new,
                "cumulative_stars": cumulative,
            }
        )
    return rows


def ascii_chart(rows: list[dict], height: int = 12, width: int = 60) -> str:
    if not rows:
        return "(no data)"
    cumulative = [r["cumulative_stars"] for r in rows]
    lo, hi = min(cumulative), max(cumulative)
    if hi == lo:
        hi = lo + 1

    n = len(cumulative)
    if n > width:
        step = n / width
        sampled = [cumulative[min(int(i * step), n - 1)] for i in range(width)]
        sampled_dates = [rows[min(int(i * step), n - 1)]["date"] for i in range(width)]
    else:
        sampled = cumulative
        sampled_dates = [r["date"] for r in rows]

    levels = [
        int(round((v - lo) / (hi - lo) * (height - 1))) for v in sampled
    ]
    grid = [[" "] * len(sampled) for _ in range(height)]
    for x, lvl in enumerate(levels):
        for y in range(lvl + 1):
            grid[height - 1 - y][x] = "#" if y == lvl else "|"

    label_w = max(len(f"{hi:,}"), len(f"{lo:,}"))
    lines = []
    for row_idx, row in enumerate(grid):
        if row_idx == 0:
            label = f"{hi:,}".rjust(label_w)
        elif row_idx == height - 1:
            label = f"{lo:,}".rjust(label_w)
        else:
            label = " " * label_w
        lines.append(f"{label} | {''.join(row)}")
    lines.append(" " * label_w + " +" + "-" * len(sampled))
    start, end = sampled_dates[0], sampled_dates[-1]
    axis_width = max(len(sampled), len(start) + len(end) + 1)
    gap = axis_width - len(start) - len(end)
    lines.append(" " * (label_w + 3) + start + " " * gap + end)
    return "\n".join(lines)


def render_png(rows: list[dict], out_path: str, title: str) -> None:
    try:
        import matplotlib  # type: ignore
        matplotlib.use("Agg")
        import matplotlib.dates as mdates  # type: ignore
        import matplotlib.pyplot as plt  # type: ignore
    except ImportError as e:
        raise GitHubError(
            "matplotlib is required for --png output. Install with: pip install matplotlib"
        ) from e

    dates = [datetime.fromisoformat(r["date"]) for r in rows]
    cumulative = [r["cumulative_stars"] for r in rows]
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(dates, cumulative, color="#f39c12", linewidth=2)
    ax.fill_between(dates, cumulative, alpha=0.2, color="#f39c12")
    ax.set_title(title)
    ax.set_ylabel("Total stars")
    ax.set_xlabel("Date")
    ax.grid(True, alpha=0.3)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d"))
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out_path, dpi=120)
    plt.close(fig)


def write_csv(rows: list[dict], stream) -> None:
    writer = csv.DictWriter(stream, fieldnames=["date", "new_stars", "cumulative_stars"])
    writer.writeheader()
    writer.writerows(rows)


def summary(rows: list[dict], info: dict, window_days: int) -> str:
    if not rows:
        return "No stars in window."
    first, last = rows[0], rows[-1]
    gained = last["cumulative_stars"] - first["cumulative_stars"] + first["new_stars"]
    avg = gained / max(1, window_days)
    peak = max(rows, key=lambda r: r["new_stars"])
    return (
        f"Repo:          {info['full_name']}\n"
        f"Total stars:   {info['stargazers_count']:,}\n"
        f"Window:        {first['date']} to {last['date']} ({window_days} days)\n"
        f"Stars gained:  {gained:,}\n"
        f"Avg per day:   {avg:.1f}\n"
        f"Peak day:      {peak['date']} (+{peak['new_stars']:,})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch the star growth trajectory of a GitHub repository."
    )
    parser.add_argument("repo", help="owner/repo or a GitHub URL")
    parser.add_argument(
        "--days", type=int, default=365,
        help="size of the trailing window in days (default: 365). Use 0 for all-time.",
    )
    parser.add_argument(
        "--bucket", choices=["day", "week", "month"], default="day",
        help="time bucket for the series (default: day)",
    )
    parser.add_argument(
        "--format", choices=["text", "csv", "json"], default="text",
        help="output format for the series (default: text)",
    )
    parser.add_argument("--out", help="write series to this file instead of stdout")
    parser.add_argument("--png", help="also render a PNG chart to this path")
    parser.add_argument(
        "--token", default=os.environ.get("GITHUB_TOKEN"),
        help="GitHub token (defaults to $GITHUB_TOKEN)",
    )
    parser.add_argument(
        "--no-progress", action="store_true", help="suppress pagination progress on stderr"
    )
    args = parser.parse_args(argv)

    try:
        owner, repo = parse_repo(args.repo)
    except ValueError as e:
        parser.error(str(e))

    now = datetime.now(timezone.utc)
    since: datetime | None
    if args.days > 0:
        since = now - timedelta(days=args.days)
        window_days = args.days
    else:
        since = None
        window_days = 0  # filled in below from data

    try:
        info, stamps = fetch_star_timestamps(
            owner, repo, args.token, since, progress=not args.no_progress
        )
    except GitHubError as e:
        sys.stderr.write(f"Error: {e}\n")
        return 1

    total_stars = int(info.get("stargazers_count", 0))
    if not stamps:
        sys.stderr.write("No stargazer data returned for this window.\n")
        # still emit an empty series so consumers get a valid file
        starting_total = total_stars
    else:
        starting_total = total_stars - len(stamps)

    window_start = since if since is not None else (stamps[0] if stamps else now)
    window_end = now
    rows = build_timeseries(
        stamps,
        bucket=args.bucket,
        starting_total=starting_total,
        window_start=window_start,
        window_end=window_end,
    )
    if window_days == 0 and rows:
        window_days = (
            datetime.fromisoformat(rows[-1]["date"])
            - datetime.fromisoformat(rows[0]["date"])
        ).days or 1

    out_stream: io.TextIOBase
    if args.out:
        out_stream = open(args.out, "w", newline="")
    else:
        out_stream = sys.stdout

    try:
        if args.format == "csv":
            write_csv(rows, out_stream)
        elif args.format == "json":
            json.dump(
                {
                    "repo": info["full_name"],
                    "total_stars": total_stars,
                    "bucket": args.bucket,
                    "series": rows,
                },
                out_stream,
                indent=2,
            )
            out_stream.write("\n")
        else:  # text: chart + summary
            out_stream.write(
                f"Star growth for {info['full_name']} "
                f"({args.bucket} buckets, last {window_days} days)\n\n"
            )
            out_stream.write(ascii_chart(rows) + "\n\n")
            out_stream.write(summary(rows, info, window_days) + "\n")
    finally:
        if args.out:
            out_stream.close()

    if args.png:
        try:
            render_png(
                rows,
                args.png,
                title=f"{info['full_name']} — star growth ({window_days}d)",
            )
            sys.stderr.write(f"Wrote chart to {args.png}\n")
        except GitHubError as e:
            sys.stderr.write(f"Error: {e}\n")
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
