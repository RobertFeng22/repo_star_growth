#!/usr/bin/env python3
"""Tiny local web UI for star_history.

Run it, open http://localhost:8000, paste a repo URL, get a chart.
No third-party deps — uses only the stdlib on the server side and
Chart.js from a CDN on the client side.
"""
from __future__ import annotations

import html
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from star_history import (
    GitHubError,
    build_timeseries,
    fetch_star_timestamps,
    parse_repo,
)

PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("HOST", "127.0.0.1")

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>GitHub star growth</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         max-width: 720px; margin: 4em auto; padding: 0 1em; color: #222; }
  h1 { margin-bottom: 0.2em; }
  p.lede { color: #666; margin-top: 0; }
  form { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 2em; }
  input[type=text] { flex: 1 1 320px; padding: 10px 12px; font-size: 15px;
                     border: 1px solid #ccc; border-radius: 6px; }
  select, button { padding: 10px 14px; font-size: 14px; border-radius: 6px;
                   border: 1px solid #ccc; background: #fff; cursor: pointer; }
  button { background: #24292f; color: #fff; border-color: #24292f; }
  button:hover { background: #000; }
  .examples { margin-top: 1.5em; color: #666; font-size: 14px; }
  .examples a { color: #0969da; text-decoration: none; }
  .examples a:hover { text-decoration: underline; }
  code { background: #f3f3f3; padding: 1px 5px; border-radius: 3px; }
</style>
</head>
<body>
  <h1>GitHub star growth</h1>
  <p class="lede">Paste any repo URL or <code>owner/repo</code> to see its star trajectory.</p>
  <form action="/chart" method="get">
    <input type="text" name="repo" required autofocus
           placeholder="facebook/react  or  https://github.com/facebook/react">
    <select name="days">
      <option value="365" selected>Last year</option>
      <option value="180">Last 6 months</option>
      <option value="90">Last 90 days</option>
      <option value="30">Last 30 days</option>
      <option value="0">All time</option>
    </select>
    <button type="submit">Plot</button>
  </form>
  <p class="examples">
    Try:
    <a href="/chart?repo=facebook/react&days=365">facebook/react</a> ·
    <a href="/chart?repo=teableio/teable&days=365">teableio/teable</a> ·
    <a href="/chart?repo=torvalds/linux&days=365">torvalds/linux</a>
  </p>
</body>
</html>
"""

CHART_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Star growth — {repo}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
          max-width: 960px; margin: 2em auto; padding: 0 1em; color: #222; }}
  a {{ color: #0969da; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  h1 {{ margin-bottom: 0; }}
  .meta {{ color: #666; font-size: 14px; margin: 4px 0 1.5em; }}
  .controls {{ margin-bottom: 1em; }}
  .controls select {{ padding: 6px 10px; border-radius: 4px; border: 1px solid #ccc; }}
  .stats {{ display: flex; flex-wrap: wrap; gap: 2em; margin: 1.5em 0; }}
  .stat {{ min-width: 120px; }}
  .stat .n {{ font-size: 24px; font-weight: 600; }}
  .stat .l {{ color: #666; font-size: 13px; text-transform: uppercase; letter-spacing: 0.5px; }}
  #chart-wrap {{ position: relative; height: 420px; }}
  .status {{ color: #666; padding: 2em 0; }}
  .err {{ color: #b3261e; background: #fff2f0; padding: 1em; border-radius: 6px;
          border: 1px solid #f2b9b3; }}
</style>
</head>
<body>
  <p><a href="/">&larr; new search</a></p>
  <h1 id="title">{repo}</h1>
  <p class="meta" id="meta">Loading...</p>

  <div class="controls">
    <label>Window:
      <select id="days">
        <option value="30">30 days</option>
        <option value="90">90 days</option>
        <option value="180">6 months</option>
        <option value="365">1 year</option>
        <option value="0">All time</option>
      </select>
    </label>
    <label style="margin-left:1em">Bucket:
      <select id="bucket">
        <option value="day">Day</option>
        <option value="week">Week</option>
        <option value="month">Month</option>
      </select>
    </label>
  </div>

  <div class="stats" id="stats"></div>
  <div id="chart-wrap"><canvas id="chart"></canvas></div>
  <p class="status" id="status">Fetching star history from GitHub. This may take a minute for large repos...</p>

<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<script>
  const REPO = {repo_json};
  const $ = (id) => document.getElementById(id);
  let chart;

  function fmt(n) {{ return n.toLocaleString(); }}

  async function load() {{
    const days = $("days").value;
    const bucket = $("bucket").value;
    $("status").textContent = "Fetching star history...";
    $("status").classList.remove("err");
    try {{
      const url = `/api/series?repo=${{encodeURIComponent(REPO)}}&days=${{days}}&bucket=${{bucket}}`;
      const res = await fetch(url);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "request failed");
      render(data);
      $("status").textContent = "";
    }} catch (e) {{
      $("status").textContent = "Error: " + e.message;
      $("status").classList.add("err");
    }}
  }}

  function render(data) {{
    $("title").textContent = data.repo;
    $("meta").innerHTML = `${{fmt(data.total_stars)}} total stars &middot; <a href="https://github.com/${{data.repo}}" target="_blank" rel="noopener">view on GitHub</a>`;

    const rows = data.series;
    const gained = rows.length ? rows[rows.length-1].cumulative_stars - rows[0].cumulative_stars + rows[0].new_stars : 0;
    const days = data.window_days || 1;
    const peak = rows.reduce((a, b) => (b.new_stars > (a?.new_stars ?? -1) ? b : a), null);

    $("stats").innerHTML = `
      <div class="stat"><div class="n">${{fmt(gained)}}</div><div class="l">Stars gained</div></div>
      <div class="stat"><div class="n">${{(gained/days).toFixed(1)}}</div><div class="l">Avg / day</div></div>
      <div class="stat"><div class="n">${{peak ? fmt(peak.new_stars) : 0}}</div><div class="l">Peak ${{data.bucket}}</div></div>
      <div class="stat"><div class="n">${{peak ? peak.date : "-"}}</div><div class="l">Peak date</div></div>
    `;

    const labels = rows.map(r => r.date);
    const cumulative = rows.map(r => r.cumulative_stars);
    const fresh = rows.map(r => r.new_stars);

    if (chart) chart.destroy();
    chart = new Chart($("chart"), {{
      data: {{
        labels,
        datasets: [
          {{ type: "line", label: "Total stars", data: cumulative, yAxisID: "y",
             borderColor: "#f39c12", backgroundColor: "rgba(243,156,18,0.15)",
             fill: true, tension: 0.2, pointRadius: 0, borderWidth: 2 }},
          {{ type: "bar", label: `New stars / ${{data.bucket}}`, data: fresh, yAxisID: "y1",
             backgroundColor: "rgba(9,105,218,0.35)" }},
        ],
      }},
      options: {{
        responsive: true, maintainAspectRatio: false,
        interaction: {{ mode: "index", intersect: false }},
        scales: {{
          y:  {{ position: "left",  title: {{ display: true, text: "Total stars" }} }},
          y1: {{ position: "right", title: {{ display: true, text: "New stars" }},
                 grid: {{ drawOnChartArea: false }} }},
        }},
      }},
    }});
  }}

  $("days").addEventListener("change", load);
  $("bucket").addEventListener("change", load);

  const initial = new URLSearchParams(location.search);
  if (initial.get("days")) $("days").value = initial.get("days");
  if (initial.get("bucket")) $("bucket").value = initial.get("bucket");
  load();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter default log
        sys.stderr.write(f"[{self.log_date_time_string()}] {fmt % args}\n")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, body: str) -> None:
        self._send(status, body.encode("utf-8"), "text/html; charset=utf-8")

    def _send_json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def do_GET(self) -> None:
        url = urlparse(self.path)
        qs = parse_qs(url.query)

        if url.path == "/" or url.path == "/index.html":
            self._send_html(200, INDEX_HTML)
            return

        if url.path == "/chart":
            repo = (qs.get("repo") or [""])[0]
            if not repo:
                self._send_html(400, "<p>Missing ?repo=</p>")
                return
            body = CHART_HTML.format(
                repo=html.escape(repo),
                repo_json=json.dumps(repo),
            )
            self._send_html(200, body)
            return

        if url.path == "/api/series":
            self._handle_api(qs)
            return

        self._send(404, b"not found", "text/plain; charset=utf-8")

    def _handle_api(self, qs: dict) -> None:
        repo = (qs.get("repo") or [""])[0]
        if not repo:
            self._send_json(400, {"error": "missing 'repo' parameter"})
            return
        try:
            days = int((qs.get("days") or ["365"])[0])
        except ValueError:
            self._send_json(400, {"error": "'days' must be an integer"})
            return
        bucket = (qs.get("bucket") or ["day"])[0]
        if bucket not in ("day", "week", "month"):
            self._send_json(400, {"error": "'bucket' must be day/week/month"})
            return

        try:
            owner, name = parse_repo(repo)
        except ValueError as e:
            self._send_json(400, {"error": str(e)})
            return

        token = os.environ.get("GITHUB_TOKEN")
        now = datetime.now(timezone.utc)
        since = now - timedelta(days=days) if days > 0 else None

        try:
            info, stamps = fetch_star_timestamps(owner, name, token, since, progress=False)
        except GitHubError as e:
            self._send_json(502, {"error": str(e)})
            return
        except Exception as e:
            traceback.print_exc()
            self._send_json(500, {"error": f"internal error: {e}"})
            return

        total_stars = int(info.get("stargazers_count", 0))
        starting_total = total_stars - len(stamps) if stamps else total_stars
        window_start = since if since is not None else (stamps[0] if stamps else now)
        rows = build_timeseries(
            stamps, bucket=bucket,
            starting_total=starting_total,
            window_start=window_start,
            window_end=now,
        )
        window_days = days if days > 0 else (
            (datetime.fromisoformat(rows[-1]["date"]) - datetime.fromisoformat(rows[0]["date"])).days or 1
            if rows else 0
        )
        self._send_json(200, {
            "repo": info["full_name"],
            "total_stars": total_stars,
            "bucket": bucket,
            "window_days": window_days,
            "series": rows,
        })


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    token_note = "authenticated" if os.environ.get("GITHUB_TOKEN") else "unauthenticated (60 req/hr)"
    sys.stderr.write(
        f"Serving on http://{HOST}:{PORT}  [{token_note}]\n"
        f"Ctrl-C to stop.\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\nShutting down.\n")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
