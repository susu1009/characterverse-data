# characterverse-data

Static data for the CharacterVerse app, served as plain files (GitHub Pages / Cloudflare Pages).

```
data/
  manifest.json                           version + list of sources, languages, page counts
  funnychat/
    en/popular/{n}.json                   48 characters per page, most messaged first
    images/{character_id}.webp            avatars, max 400px
  flowgpt/
    {lang}/popular/{n}.json               20 characters per page, most used first
    images/{id}.webp                      covers, max 400px, shared by all languages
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

FlowGPT page items:

```json
{ "id": "...", "name": "...", "description": "...", "welcome": "...", "tags": [],
  "uses": 0, "views": 0, "premium": false, "premium_title": null, "premium_description": null,
  "h5": null, "video": null, "image": "flowgpt/images/<id>.webp" }
```

`description` is both the card line and the chat context, `welcome` the opening message (`{{user}}`
kept for the app to fill in). FlowGPT translates the text per language, so each language gets its
own folder (`--lang vi-VN` → `flowgpt/vi/`).

## Rebuild

```bash
python3 -I scripts/clone_funnychat.py --limit 10000 --refresh
python3 -I -u scripts/clone_flowgpt.py --limit 10000 --refresh   # needs a network that allows flowgpt.com
```

The FlowGPT feed is reshuffled on every call and refuses `skip` past ~2000, so the script keeps
re-reading it and collects unseen ids until it stops finding new ones.

Requires Pillow. Image downloads are resumable; the raw API list is cached in `.cache/`.
