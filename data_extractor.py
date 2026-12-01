#!/usr/bin/env python3
"""
Extract every Archive.org item from an archive.org/search URL and export to JSON.

Output schema (JSON array):
[
  {
    "title": "<item title>",
    "image": "<direct URL to cover/title/best image or null>",
    "file": ["<direct URL to .7z/.rar/.zip>", ...]
  }
]

Uses only the Python standard library (no pip packages required).
API references:
- Scraping API: https://archive.org/help/aboutsearch.htm
- Metadata API: https://archive.org/developers/md-read.html
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlparse
from urllib.request import Request, urlopen

DEFAULT_SEARCH_URL = (
    "https://archive.org/search?query=%28r36s+AND+%28port+OR+ports%29%29"
    "+OR+subject%3A%28%22r36s+ports%22+OR+%22r36s%22+OR+%22r36s+port%22%29"
    "+OR+%28r36s%29&sort=-addeddate"
)

SCRAPE_API_URL = "https://archive.org/services/search/v1/scrape"
METADATA_API_URL = "https://archive.org/metadata/{identifier}"
DOWNLOAD_BASE_URL = "https://archive.org/download/{identifier}/{filename}"

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
ARCHIVE_EXTENSIONS = (".7z", ".rar", ".zip")

USER_AGENT = "archive-org-json-extractor/1.0 (Python urllib)"


def fetch_json(
    url: str,
    timeout: float = 30.0,
    max_retries: int = 4,
    backoff_base: float = 1.5,
) -> dict[str, Any]:
    """Fetch JSON from a URL with exponential backoff on transient errors."""
    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            last_err = exc
            # Retry on rate-limit (429) or server errors (5xx)
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                retry_after = exc.headers.get("Retry-After")
                delay = (
                    float(retry_after)
                    if retry_after and retry_after.isdigit()
                    else backoff_base * (2**attempt)
                )
                time.sleep(delay)
                continue
            raise
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(backoff_base * (2**attempt))
                continue
            raise
    assert last_err is not None
    raise last_err


def parse_search_url(search_url: str) -> tuple[str, str | None]:
    """Extract the Lucene query and Scrape-API sort expression from an Archive.org search URL."""
    parsed = urlparse(search_url)
    params = parse_qs(parsed.query)

    query_list = params.get("query") or params.get("q")
    if not query_list or not query_list[0].strip():
        raise ValueError(f"No 'query' or 'q' parameter found in URL: {search_url}")
    query = query_list[0].strip()

    sort_expr: str | None = None
    sort_list = params.get("sort")
    if sort_list and sort_list[0].strip():
        parts: list[str] = []
        for raw in sort_list[0].split(","):
            token = raw.strip()
            if not token:
                continue
            if token.startswith("-"):
                parts.append(f"{token[1:]} desc")
            elif token.startswith("+"):
                parts.append(f"{token[1:]} asc")
            elif " " in token:
                parts.append(token)
            else:
                parts.append(f"{token} asc")
        if parts:
            sort_expr = ",".join(parts)

    return query, sort_expr


def fetch_all_items(
    query: str,
    sort_expr: str | None = None,
    page_size: int = 500,
) -> list[dict[str, Any]]:
    """Retrieve every matching item via Archive.org's cursor-based Scraping API."""
    all_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    cursor: str | None = None
    count = max(100, min(page_size, 10000))  # Scrape API minimum is 100

    while True:
        params: dict[str, Any] = {
            "q": query,
            "fields": "identifier,title",
            "count": count,
        }
        if sort_expr:
            params["sorts"] = sort_expr
        if cursor:
            params["cursor"] = cursor

        url = f"{SCRAPE_API_URL}?{urlencode(params)}"
        data = fetch_json(url)

        batch = data.get("items") or []
        for item in batch:
            identifier = item.get("identifier")
            if identifier and identifier not in seen_ids:
                seen_ids.add(identifier)
                all_items.append(item)

        total = data.get("total")
        print(
            f"[search] fetched {len(all_items)}"
            + (f" / {total}" if total is not None else "")
            + " items...",
            file=sys.stderr,
        )

        cursor = data.get("cursor")
        if not cursor or not batch:
            break

    return all_items


def build_download_url(identifier: str, filename: str) -> str:
    """Construct a properly URL-encoded Archive.org direct download URL."""
    return DOWNLOAD_BASE_URL.format(
        identifier=quote(identifier, safe=""),
        filename=quote(filename, safe="/"),
    )


def select_best_image(identifier: str, files: list[dict[str, Any]]) -> str | None:
    """
    Pick the best image URL from an item's file list.

    Priority:
      1. Filename starting with 'cover' (e.g., cover.png, cover.jpg)
      2. Filename starting with 'title' (e.g., title.png, title.jpg)
      3. Any other original image file (excluding __ia_thumb.jpg)
      4. Any remaining image file (including __ia_thumb.jpg or derivatives)
    """
    image_files: list[dict[str, Any]] = []
    for entry in files:
        name = entry.get("name", "")
        if name.lower().endswith(IMAGE_EXTENSIONS):
            image_files.append(entry)

    if not image_files:
        return None

    def rank(entry: dict[str, Any]) -> tuple[int, int, str]:
        name = entry.get("name", "")
        basename = Path(name).name.lower()
        stem = Path(name).stem.lower()
        is_original = entry.get("source") == "original"
        is_ia_thumb = basename == "__ia_thumb.jpg"

        if stem == "cover" or stem.startswith("cover"):
            priority = 0
        elif stem == "title" or stem.startswith("title"):
            priority = 1
        elif is_original and not is_ia_thumb:
            priority = 2
        elif not is_ia_thumb:
            priority = 3
        else:
            priority = 4

        # Prefer PNG/JPG over other formats within the same priority tier
        ext_order = {
            ".png": 0,
            ".jpg": 1,
            ".jpeg": 2,
            ".webp": 3,
            ".gif": 4,
            ".bmp": 5,
        }
        ext_rank = ext_order.get(Path(name).suffix.lower(), 9)
        return (priority, ext_rank, name.lower())

    best = min(image_files, key=rank)
    return build_download_url(identifier, best["name"])


def extract_archive_files(identifier: str, files: list[dict[str, Any]]) -> list[str]:
    """Return direct download URLs for all .7z, .rar, and .zip files in an item."""
    urls: list[str] = []
    for entry in files:
        name = entry.get("name", "")
        if name.lower().endswith(ARCHIVE_EXTENSIONS):
            urls.append(build_download_url(identifier, name))
    return urls


def fetch_item_record(search_item: dict[str, Any]) -> dict[str, Any]:
    """Fetch metadata for one Archive.org item and format it to the target JSON schema."""
    identifier = search_item["identifier"]
    fallback_title = search_item.get("title") or identifier

    url = METADATA_API_URL.format(identifier=quote(identifier, safe=""))
    data = fetch_json(url)

    metadata = data.get("metadata") or {}
    raw_title = metadata.get("title", fallback_title)
    if isinstance(raw_title, list):
        title = str(raw_title[0]) if raw_title else str(fallback_title)
    else:
        title = str(raw_title) if raw_title else str(fallback_title)

    files = data.get("files") or []
    image_url = select_best_image(identifier, files)
    archive_urls = extract_archive_files(identifier, files)

    return {
        "title": title,
        "image": image_url,
        "file": archive_urls,
    }


def extract_search_to_json(
    search_url: str,
    output_path: Path,
    workers: int = 5,
    only_with_archives: bool = False,
) -> list[dict[str, Any]]:
    """Run the full extraction pipeline and write the JSON file."""
    query, sort_expr = parse_search_url(search_url)
    print(f"[info] query: {query}", file=sys.stderr)
    if sort_expr:
        print(f"[info] sort:  {sort_expr}", file=sys.stderr)

    items = fetch_all_items(query, sort_expr=sort_expr)
    total = len(items)
    print(f"[info] fetching file metadata for {total} items...", file=sys.stderr)

    # Preserve original search ordering
    results: list[dict[str, Any] | None] = [None] * total
    errors = 0

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        future_to_idx = {
            executor.submit(fetch_item_record, item): idx
            for idx, item in enumerate(items)
        }
        completed = 0
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            completed += 1
            try:
                results[idx] = future.result()
            except Exception as exc:
                errors += 1
                ident = items[idx].get("identifier", "unknown")
                print(f"[warn] failed to fetch '{ident}': {exc}", file=sys.stderr)
                results[idx] = {
                    "title": items[idx].get("title") or ident,
                    "image": None,
                    "file": [],
                }
            if completed % 25 == 0 or completed == total:
                print(
                    f"[metadata] processed {completed} / {total} items...",
                    file=sys.stderr,
                )

    final_records = [r for r in results if r is not None]
    if only_with_archives:
        final_records = [r for r in final_records if r["file"]]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(final_records, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(
        f"[done] wrote {len(final_records)} records to {output_path}"
        + (f" ({errors} metadata errors)" if errors else ""),
        file=sys.stderr,
    )
    return final_records


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract all archives from an Archive.org search URL to JSON."
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_SEARCH_URL,
        help="Archive.org search URL (defaults to the R36S ports query).",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="r36s_archives.json",
        help="Output JSON file path (default: r36s_archives.json).",
    )
    parser.add_argument(
        "-w",
        "--workers",
        type=int,
        default=5,
        help="Number of concurrent metadata requests (default: 5).",
    )
    parser.add_argument(
        "--only-with-archives",
        action="store_true",
        help="Exclude items that have no .7z, .rar, or .zip files.",
    )
    args = parser.parse_args()

    extract_search_to_json(
        search_url=args.url,
        output_path=Path(args.output),
        workers=args.workers,
        only_with_archives=args.only_with_archives,
    )


if __name__ == "__main__":
    main()