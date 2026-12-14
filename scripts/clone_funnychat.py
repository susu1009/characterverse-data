#!/usr/bin/env python3
"""Clone the top-N most popular SFW FunnyChat characters into static JSON pages + WebP avatars.

Output layout (relative to the repo root):
  data/manifest.json
  data/funnychat/en/popular/{n}.json      48 items per page, same as the app's per_page
  data/funnychat/images/{character_id}.webp

Raw API hits are cached in .cache/funnychat_raw.json (git-ignored) so the pages can be rebuilt
without hitting the API again. Image downloads are resumable: existing .webp files are skipped.

Usage:
  python3 -I scripts/clone_funnychat.py --limit 10000
  python3 -I scripts/clone_funnychat.py --limit 100 --refresh   # small test batch, re-fetch list
"""
import argparse
import io
import json
import math
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "funnychat"
CACHE = ROOT / ".cache" / "funnychat_raw.json"

API = "https://funnychat.win/multi_search"
CDN = "https://cdn.nd-api.com/"
UA = "Dalvik/2.1.0 (Linux; U; Android 15; SM-S918N Build/AP3A.240905.015.A2)"

# Same NSFW guard as the app (SearchDto.BASE_FILTER_BY) plus NSFW avatars.
FILTER = ("tags:![Step-Family,NSFW,Oral,Vore,Flatulence,Masochistic,Watersport,CNC,Impregnation,"
          "Lactation,Anal] && is_nsfw:false && avatar_is_nsfw:false")
FIELDS = ("character_id,name,title,tags,creator_username,avatar_url,avatar_is_nsfw,is_nsfw,"
          "num_messages,rating_score,token_count,type,greeting")
API_PAGE = 250       # Typesense max per_page
APP_PAGE = 48        # items per static page (matches the app)
IMG_MAX = 400        # longest edge, px
IMG_QUALITY = 78


def post_json(url, body, retries=4):
    data = json.dumps(body).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            if attempt == retries - 1:
                raise
            print(f"  retry {attempt + 1}: {e}", file=sys.stderr)
            time.sleep(2 * (attempt + 1))


def fetch_list(limit):
    docs, seen, page = [], set(), 1
    while len(docs) < limit:
        res = post_json(API, {"searches": [{
            "q": "", "collection": "public_characters_alias",
            "query_by": "name,title,tags,creator_username,character_id,type",
            "include_fields": FIELDS, "filter_by": FILTER,
            "sort_by": "num_messages:desc", "highlight_fields": "none",
            "page": page, "per_page": API_PAGE}]})["results"][0]
        hits = res.get("hits") or []
        if not hits:
            break
        for h in hits:
            d = h.get("document") or {}
            cid, name = d.get("character_id"), (d.get("name") or "").strip()
            if not cid or not name or cid in seen or d.get("is_nsfw") or d.get("avatar_is_nsfw"):
                continue
            seen.add(cid)
            docs.append(d)
        print(f"  list page {page}: {len(docs)}/{limit} (found {res.get('found')})")
        page += 1
        time.sleep(0.3)
    return docs[:limit]


def download_image(doc):
    cid, path = doc["character_id"], doc.get("avatar_url")
    dest = OUT / "images" / f"{cid}.webp"
    if dest.exists():
        return cid, True, "cached"
    if not path:
        return cid, False, "no avatar_url"
    url = path if path.startswith("http") else CDN + path.lstrip("/")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            img = Image.open(io.BytesIO(raw))
            img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
            img.thumbnail((IMG_MAX, IMG_MAX), Image.LANCZOS)
            tmp = dest.with_suffix(".tmp")
            img.save(tmp, "WEBP", quality=IMG_QUALITY, method=6)
            tmp.replace(dest)
            return cid, True, "ok"
        except Exception as e:  # noqa: BLE001
            err = str(e)
            if "404" in err:
                break
            time.sleep(1 + attempt)
    return cid, False, err


ROLE_CACHE = ROOT / ".cache" / "funnychat_roleinfo.json"


def fetch_summary(cid):
    """GET v2/characters/{id}/role-info → scene summary (the chat's opening context)."""
    url = f"https://funnychat.win/v2/characters/{cid}/role-info"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return cid, True, (json.load(r).get("summary") or "").strip()
        except Exception as e:  # noqa: BLE001
            if "404" in str(e):
                return cid, True, ""  # no role-info: cache as empty so it is not retried
            time.sleep(1 + attempt)
    return cid, False, None


def fetch_summaries(docs, workers):
    cache = json.loads(ROLE_CACHE.read_text()) if ROLE_CACHE.exists() else {}
    todo = [d["character_id"] for d in docs if d["character_id"] not in cache]
    print(f"role-info: {len(docs) - len(todo)} cached, {len(todo)} to fetch…")
    failed = 0
    with ThreadPoolExecutor(workers) as pool:
        futures = [pool.submit(fetch_summary, cid) for cid in todo]
        for i, f in enumerate(as_completed(futures), 1):
            cid, success, summary = f.result()
            if success:
                cache[cid] = summary
            else:
                failed += 1
            if i % 500 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)} failed={failed}")
                ROLE_CACHE.write_text(json.dumps(cache, ensure_ascii=False))
    return cache


def to_item(doc, has_image, summary=None):
    return {
        "id": doc["character_id"],
        "name": doc["name"].strip(),
        "title": (doc.get("title") or "").strip() or None,
        "tags": [t for t in (doc.get("tags") or []) if t and t.strip()],
        "creator": doc.get("creator_username"),
        "messages": doc.get("num_messages"),
        "rating": doc.get("rating_score"),
        "tokens": doc.get("token_count"),
        "type": doc.get("type"),
        "image": f"funnychat/images/{doc['character_id']}.webp" if has_image else None,
        "greeting": (doc.get("greeting") or "").strip() or None,
        # role-info summary: the scene shown above the greeting when the chat opens.
        "summary": summary or None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10000)
    ap.add_argument("--refresh", action="store_true", help="re-fetch the list even if cached")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    CACHE.parent.mkdir(parents=True, exist_ok=True)
    (OUT / "images").mkdir(parents=True, exist_ok=True)

    if CACHE.exists() and not args.refresh and len(json.loads(CACHE.read_text())) >= args.limit:
        docs = json.loads(CACHE.read_text())[:args.limit]
        print(f"list: {len(docs)} from cache")
    else:
        print("fetching list…")
        docs = fetch_list(args.limit)
        CACHE.write_text(json.dumps(docs, ensure_ascii=False))

    print(f"images: {len(docs)} with {args.workers} workers…")
    ok, failed = set(), {}
    with ThreadPoolExecutor(args.workers) as pool:
        futures = [pool.submit(download_image, d) for d in docs]
        for i, f in enumerate(as_completed(futures), 1):
            cid, success, msg = f.result()
            (ok.add(cid) if success else failed.__setitem__(cid, msg))
            if i % 250 == 0 or i == len(docs):
                print(f"  {i}/{len(docs)} ok={len(ok)} failed={len(failed)}")

    # Drop avatars of characters that fell out of the list (ranking shifts between runs).
    keep = {d["character_id"] for d in docs}
    orphans = [p for p in (OUT / "images").glob("*.webp") if p.stem not in keep]
    for p in orphans:
        p.unlink()
    if orphans:
        print(f"removed {len(orphans)} orphan images")

    # Rebuild pages from scratch so a smaller run never leaves stale pages behind.
    popular = OUT / "en" / "popular"
    popular.mkdir(parents=True, exist_ok=True)
    for old in popular.glob("*.json"):
        old.unlink()
    summaries = fetch_summaries(docs, args.workers)
    items = [to_item(d, d["character_id"] in ok, summaries.get(d["character_id"])) for d in docs]
    total_pages = math.ceil(len(items) / APP_PAGE)
    for n in range(total_pages):
        chunk = items[n * APP_PAGE:(n + 1) * APP_PAGE]
        (popular / f"{n + 1}.json").write_text(json.dumps(
            {"page": n + 1, "total_pages": total_pages, "items": chunk},
            ensure_ascii=False, separators=(",", ":")))

    manifest_path = DATA / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"sources": {}}
    manifest["version"] = int(time.strftime("%Y%m%d%H%M"))
    manifest["sources"]["funnychat"] = {
        "languages": ["en"], "default_language": "en",
        "lists": {"popular": {"pages": total_pages, "per_page": APP_PAGE, "items": len(items)}},
        "images": "funnychat/images/{id}.webp",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))

    if failed:
        (ROOT / ".cache" / "funnychat_failed_images.json").write_text(json.dumps(failed, indent=2))
    print(f"done: {len(items)} items, {total_pages} pages, images ok={len(ok)} failed={len(failed)}")


if __name__ == "__main__":
    main()
