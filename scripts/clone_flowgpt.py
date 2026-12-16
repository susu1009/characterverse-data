#!/usr/bin/env python3
"""Clone the most-used SFW FlowGPT (Emochi) characters into static JSON pages + WebP covers.

FlowGPT ships the whole chat context inline (description + welcomeMessage), so unlike FunnyChat
no extra per-character call is needed: one item here is everything the chat screen needs.

Output layout (relative to the repo root):
  data/manifest.json
  data/flowgpt/{lang}/popular/{n}.json   20 items per page, same as the app's PAGE_SIZE
  data/flowgpt/images/{id}.webp          shared by every language

FlowGPT translates title/description/welcome per language (x-flow-language "vi-VN" etc.), so each
--lang gets its own folder; images are downloaded once.

Raw API hits are cached in .cache/flowgpt_raw_{lang}.json (git-ignored). Image downloads resume.

Usage (needs a network that does not block flowgpt.com):
  python3 -I -u scripts/clone_flowgpt.py --limit 200 --refresh        # small test
  python3 -I -u scripts/clone_flowgpt.py --limit 10000
  python3 -I -u scripts/clone_flowgpt.py --limit 10000 --lang vi-VN   # Vietnamese text, same ids
"""
import argparse
import io
import json
import math
import sys
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "flowgpt"
CACHE_DIR = ROOT / ".cache"

HOST = "https://mobile-backend.flowgpt.com"
APP_VERSION = "2.2.14"
API_PAGE = 100       # homepage take (100 works)
MAX_SKIP = 2000      # homepage answers 400 past ~2000; the feed is reshuffled on every call
APP_PAGE = 20        # items per static page (matches FlowGptStoryDataSource.PAGE_SIZE)
IMG_MAX = 400
IMG_QUALITY = 78
STALE_PAGES = 20     # stop after this many calls in a row bring (almost) nothing new

GUEST_ID = str(uuid.uuid4())
UNIQUE_ID = uuid.uuid4().hex[:16]


def headers(lang):
    return {
        "Accept": "application/json", "Content-Type": "application/json",
        "platform": "mobile", "User-Agent": "okhttp/4.12.0", "x-app-id": "0",
        "x-flow-app-version": APP_VERSION, "x-flow-userid": GUEST_ID, "x-flow-device-id": GUEST_ID,
        "x-flow-device-unique-id": UNIQUE_ID, "x-flow-ios-idfv": UNIQUE_ID,
        "x-flow-platform-os": "android", "x-flow-os-version": "34",
        "x-flow-language": lang, "x-flow-country": lang.split("-")[-1] if "-" in lang else "US",
        "x-flow-timezone-offset": "0",
    }


def get_json(url, lang, retries=4):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers(lang))
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            return json.loads(body)
        except Exception as e:  # noqa: BLE001
            if attempt == retries - 1:
                raise
            print(f"  retry {attempt + 1}: {e}", file=sys.stderr)
            time.sleep(2 * (attempt + 1))


def homepage_url(skip, lang):
    q = {
        "feedType": "MOBILE_COLD_START", "take": API_PAGE, "skip": skip, "userAB": "Test 2",
        "gender": "All", "systemLanguage": lang, "userLanguage": lang, "systemTime": "0",
        "deviceName": "Pixel 7", "deviceModel": "Pixel 7", "deviceBrand": "google",
        "systemName": "Android", "systemVersion": "14", "networkStatus": "wifi",
        "screenResolution": "411.4x914.3", "deeplink": "",
    }
    return f"{HOST}/prompt/homepage?{urllib.parse.urlencode(q)}"


def fetch_list(limit, lang):
    """Collect [limit] unique SFW prompts from the homepage feed.

    The feed is reshuffled on every call and refuses skip > ~2000, so walk skip 0..MAX_SKIP over
    and over, keeping only unseen ids, until the target is reached or calls stop finding new ones.
    """
    docs, seen, skip, stale, calls = [], set(), 0, 0, 0
    while len(docs) < limit and stale < STALE_PAGES:
        try:
            prompts = (get_json(homepage_url(skip, lang), lang, retries=2) or {}).get("prompts") or []
        except Exception as e:  # noqa: BLE001
            print(f"  skip={skip}: {e} -> wrap")
            prompts = []
        calls += 1
        added = 0
        for p in prompts:
            pid, title = p.get("id"), (p.get("title") or "").strip()
            if not pid or not title or pid in seen or p.get("nsfw"):
                continue
            seen.add(pid)
            docs.append(p)
            added += 1
        stale = stale + 1 if added < API_PAGE // 20 else 0
        skip = skip + API_PAGE if prompts and skip + API_PAGE <= MAX_SKIP else 0
        if calls % 20 == 0:
            print(f"  call {calls}: {len(docs)}/{limit} unique (last call +{added})")
        time.sleep(0.3)
    print(f"  feed done after {calls} calls: {len(docs)} unique")
    if len(docs) < limit:
        sweep_tags(docs, seen, limit, lang)
    # Most-used first, like the FunnyChat clone (feed order is personalised and shifts per call).
    docs.sort(key=lambda p: p.get("uses") or p.get("conversationCount") or 0, reverse=True)
    return docs[:limit]


# FlowGPT category names (the filter API wants the English `originalName`), as in the app's
# StoryTabCatalog. Tags seen on already-collected prompts are swept too.
CATEGORIES = [
    "Premium", "Romance", "Drama", "Slice of Life", "Comedy", "School", "Dark Romance", "BL", "Family",
    "Supernatural", "Coming of Age", "Conflict", "Friendship", "Adventure", "Fantasy", "Roleplay",
    "Horror", "Crime", "Entertainment Industry", "Military", "Ancient Court", "Knight & Kingdom",
    "Urban Superpower", "Magic Academy", "Vampire & Werewolf", "Gods & Demons", "ABO World",
    "Sci-Fi Interstellar", "Post-apocalyptic Survival", "Rebirth & Time-Travel", "Anime & Game World",
    "Claimed by the Powerful", "Tame the Villain", "Melt a Cold Heart", "Win Her Back",
    "Adored by Many", "Office Romance", "Care for the Fragile", "Fight Side by Side", "Angsty BE",
]


def post_filter(tag, skip, lang):
    body = {
        "nsfw": "false", "take": str(API_PAGE), "skip": str(skip), "deviceType": "mobile",
        "from": "explore", "tagsRelation": "or", "tags": [[tag]], "gender": "All",
        "systemLanguage": lang, "userLanguage": lang, "systemTime": "0", "deviceName": "Pixel 7",
        "deviceModel": "Pixel 7", "deviceBrand": "google", "systemName": "Android",
        "systemVersion": "14", "networkStatus": "wifi", "screenResolution": "411.4x914.3", "deeplink": "",
    }
    req = urllib.request.Request(f"{HOST}/prompt/v2/filter", data=json.dumps(body).encode(),
                                 headers=headers(lang), method="POST")
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r).get("prompts") or []
        except Exception as e:  # noqa: BLE001
            if "400" in str(e) or attempt == 1:
                return []
            time.sleep(2)


def sweep_tags(docs, seen, limit, lang):
    """Top up [docs] from Filter v2, tag by tag (each tag also stops at skip ~2000)."""
    counts = {}
    for d in docs:
        for t in d.get("Tag") or []:
            if t.get("name"):
                counts[t["name"]] = counts.get(t["name"], 0) + 1
    tags = CATEGORIES + [t for t, _ in sorted(counts.items(), key=lambda x: -x[1]) if t not in CATEGORIES][:150]
    for n, tag in enumerate(tags, 1):
        if len(docs) >= limit:
            break
        before = len(docs)
        for skip in range(0, MAX_SKIP + 1, API_PAGE):
            prompts = post_filter(tag, skip, lang)
            if not prompts:
                break
            fresh = 0
            for p in prompts:
                pid, title = p.get("id"), (p.get("title") or "").strip()
                if pid and title and pid not in seen and not p.get("nsfw"):
                    seen.add(pid)
                    docs.append(p)
                    fresh += 1
            time.sleep(0.3)
            if len(docs) >= limit:
                break
        print(f"  tag {n}/{len(tags)} {tag!r}: +{len(docs) - before} -> {len(docs)}")


def is_video(url):
    return url.split("?")[0].lower().endswith(".mp4")


def image_source(p):
    cover, thumb = p.get("coverURL") or None, p.get("thumbnailURL") or None
    return thumb if cover and is_video(cover) else (cover or thumb)


def download_image(p):
    pid, url = p["id"], image_source(p)
    dest = OUT / "images" / f"{pid}.webp"
    if dest.exists():
        return pid, True, "cached"
    if not url or is_video(url):
        return pid, False, "no image"
    err = ""
    for attempt in range(3):
        try:
            safe_url = urllib.parse.quote(url, safe=":/?&=%#~+,;@!$'()*")  # some paths carry spaces
            req = urllib.request.Request(safe_url, headers={"User-Agent": "okhttp/4.12.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            img = Image.open(io.BytesIO(raw))
            img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
            img.thumbnail((IMG_MAX, IMG_MAX), Image.LANCZOS)
            tmp = dest.with_suffix(".tmp")
            img.save(tmp, "WEBP", quality=IMG_QUALITY, method=6)
            tmp.replace(dest)
            return pid, True, "ok"
        except Exception as e:  # noqa: BLE001
            err = str(e)
            if "404" in err:
                break
            time.sleep(1 + attempt)
    return pid, False, err


def clean(s):
    s = (s or "").strip()
    return s or None


def to_item(p, has_image):
    cover = p.get("coverURL") or ""
    h5 = p.get("h5Url") or ""
    return {
        "id": p["id"],
        "name": p["title"].strip(),
        "description": clean(p.get("description")),       # card line + chat context
        "welcome": clean(p.get("welcomeMessage")),          # opening line ({{user}} kept)
        "tags": [t["name"] for t in (p.get("Tag") or []) if t.get("name")],
        "uses": p.get("uses"),
        "views": p.get("views"),
        "premium": (p.get("promptSource") or "").lower() == "premium",
        "premium_title": clean((p.get("premiumTitle") or "").strip("✨ \n")),
        "premium_description": clean(p.get("premiumDescription")),
        "h5": h5 if h5.startswith("https://") else None,
        "video": cover if is_video(cover) else None,         # remote, not cloned
        "image": f"flowgpt/images/{p['id']}.webp" if has_image else None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10000)
    ap.add_argument("--lang", default="en-US", help="FlowGPT language tag, e.g. en-US, vi-VN")
    ap.add_argument("--refresh", action="store_true", help="re-fetch the list even if cached")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    folder = args.lang.split("-")[0] if not args.lang.startswith("zh") else args.lang
    cache = CACHE_DIR / f"flowgpt_raw_{args.lang}.json"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (OUT / "images").mkdir(parents=True, exist_ok=True)

    if cache.exists() and not args.refresh and len(json.loads(cache.read_text())) >= args.limit:
        docs = json.loads(cache.read_text())[:args.limit]
        print(f"list: {len(docs)} from cache")
    else:
        print(f"fetching feed ({args.lang})…")
        docs = fetch_list(args.limit, args.lang)
        cache.write_text(json.dumps(docs, ensure_ascii=False))

    print(f"images: {len(docs)} with {args.workers} workers…")
    ok, failed = set(), {}
    with ThreadPoolExecutor(args.workers) as pool:
        futures = [pool.submit(download_image, d) for d in docs]
        for i, f in enumerate(as_completed(futures), 1):
            pid, success, msg = f.result()
            (ok.add(pid) if success else failed.__setitem__(pid, msg))
            if i % 250 == 0 or i == len(docs):
                print(f"  {i}/{len(docs)} ok={len(ok)} failed={len(failed)}")

    popular = OUT / folder / "popular"
    popular.mkdir(parents=True, exist_ok=True)
    for old in popular.glob("*.json"):
        old.unlink()
    items = [to_item(d, d["id"] in ok) for d in docs]
    total_pages = math.ceil(len(items) / APP_PAGE)
    for n in range(total_pages):
        chunk = items[n * APP_PAGE:(n + 1) * APP_PAGE]
        (popular / f"{n + 1}.json").write_text(json.dumps(
            {"page": n + 1, "total_pages": total_pages, "items": chunk},
            ensure_ascii=False, separators=(",", ":")))

    # Images are shared across languages: only prune those no language folder references.
    used = set()
    for lang_dir in OUT.iterdir():
        for page in (lang_dir / "popular").glob("*.json") if lang_dir.name != "images" else []:
            used.update(i["id"] for i in json.loads(page.read_text())["items"])
    orphans = [p for p in (OUT / "images").glob("*.webp") if p.stem not in used]
    for p in orphans:
        p.unlink()
    if orphans:
        print(f"removed {len(orphans)} orphan images")

    manifest_path = DATA / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"sources": {}}
    manifest["version"] = int(time.strftime("%Y%m%d%H%M"))
    src = manifest["sources"].setdefault("flowgpt", {
        "languages": [], "default_language": "en", "lists": {}, "images": "flowgpt/images/{id}.webp"})
    if folder not in src["languages"]:
        src["languages"].append(folder)
    src["lists"].setdefault("popular", {})[folder] = {
        "pages": total_pages, "per_page": APP_PAGE, "items": len(items)}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))

    if failed:
        (CACHE_DIR / f"flowgpt_failed_images_{args.lang}.json").write_text(json.dumps(failed, indent=2))
    print(f"done: {len(items)} items, {total_pages} pages, images ok={len(ok)} failed={len(failed)}")


if __name__ == "__main__":
    main()
