# characterverse-data

Static data for the CharacterVerse app, served as plain files (GitHub Pages / Cloudflare Pages).

```
data/
  manifest.json                           version + list of sources, languages, page counts
  funnychat/
    en/popular/{n}.json                   48 characters per page, most messaged first
    images/{character_id}.webp            avatars, max 400px
```

Page format:

```json
{ "page": 1, "total_pages": 209, "items": [ { "id": "...", "name": "...", "title": "...",
  "tags": [], "creator": "...", "messages": 0, "rating": 0.0, "tokens": 0, "type": "STANDARD",
  "image": "funnychat/images/<id>.webp", "greeting": "...", "summary": "..." } ] }
```

`greeting` (opening message) and `summary` (scene context from the role-info API) carry everything
the chat screen needs, so opening a character makes no API call. `summary` is null when the source
has none. `image` is relative to `data/`. The app should read `manifest.json` first and only re-download
pages when `version` changes.

## Rebuild

```bash
python3 -I scripts/clone_funnychat.py --limit 10000 --refresh
```

Requires Pillow. Image downloads are resumable; the raw API list is cached in `.cache/`.
