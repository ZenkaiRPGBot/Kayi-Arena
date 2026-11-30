# Kayi Arena — Character Browser Integration Guide (Backend 1.0)

This guide shows how Telegram handlers (`ArenaTelegramCoordinator`, `/list`, and the upcoming Character Browser 2.0 UI) call `CharacterBrowserService` and `CharacterMediaResolver` without loading full datasets into memory or exposing private evaluation fields.

---

## 1. Initialization
`ArenaTelegramCoordinator` initializes `self.browser_service` automatically:

```python
from app.database import CharacterBrowserService
from app.scoring import DatasetKind

browser = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)
```

---

## 2. List Public Universes & Collection Statistics

```python
universes = coordinator.browser_service.list_public_universes()
stats = coordinator.browser_service.get_collection_statistics()
```

**Actual isolated fixture response (`universes[0].to_dict()`):**
```json
{
  "universe_id": "naruto",
  "name": "Naruto",
  "emoji": "🍥",
  "dataset_version": "naruto-prod-v1",
  "total_characters": 14,
  "draft_eligible_characters": 14,
  "temporarily_unavailable_characters": 0,
  "rarity_counts": {
    "Common": 1,
    "Uncommon": 0,
    "Rare": 12,
    "Epic": 0,
    "Legendary": 1
  },
  "artwork_available_count": 14
}
```

---

## 3. Browse, Filter by Rarity, and Paginate

```python
page = coordinator.browser_service.browse_characters(
    universe_id="naruto",
    rarity="Legendary",  # or None / "all"
    page=0,
    page_size=8,
)
```

---

## 4. Unicode-Safe Search with Snapshot Tokens

```python
page = coordinator.browser_service.search_characters(
    "yugao",
    universe_id="naruto",
    page=0,
    page_size=5,
)
```

**Actual isolated fixture response:**
```json
{
  "page": 0,
  "total_pages": 1,
  "total_matching": 1,
  "catalogue_version": "ds63eb7d449e50:ctx1a2b3c4d5e6f",
  "item_tokens": ["15d7570de307"],
  "items": [
    {
      "character_id": "naruto_c01",
      "name": "Yūgao Uzuki",
      "canonical_version": "Shippuden",
      "aliases": [],
      "universe_id": "naruto",
      "universe_name": "Naruto",
      "universe_emoji": "🍥",
      "rarity": "Common",
      "rarity_emoji": "⚪",
      "availability": "draft_eligible",
      "draft_eligible": true,
      "dataset_version": "naruto-prod-v1",
      "artwork": {
        "url_or_ref": "https://cdn.example.com/naruto_c01.jpg",
        "source_ref": "Dattebayo API",
        "mime_type": "image/jpeg",
        "width": 512,
        "height": 512,
        "checksum": "sha:naruto_c01",
        "validation_status": "verified",
        "has_valid_ref": true
      },
      "description": ""
    }
  ]
}
```

---

## 5. Secure Individual Character Detail Lookup (Stale Callback Protection)

When a user clicks a numbered button from a paginated list, encode `(character_id, page.catalogue_version, page.token_for(idx))` or store them in the browser session, then validate on lookup:

`page.catalogue_version` has the format `ds<12 hex>:ctx<12 hex>` (30 characters,
for example `ds63eb7d449e50:ctx1a2b3c4d5e6f`). Adding the 12-character
selection token and the `character_id` can approach Telegram's 64-byte
`callback_data` limit, after which `encode_cb` rejects the payload. Store the
version in the browser session and send only the token when callback length is
tight.

```python
detail = coordinator.browser_service.get_character_detail(
    "naruto_c00",
    universe_id="naruto",
    expected_catalogue_version=page.catalogue_version,
    selection_token=page.token_for(0),
)
```

`expected_catalogue_version` may also come from a combined page created with
`universe_id=None`. A universe-scoped detail lookup accepts that combined
snapshot while every active published dataset is unchanged; the selection is
rejected after any dataset publication changes.

**Actual isolated fixture response (`detail.to_public_dict()`):**
```json
{
  "character_id": "naruto_c00",
  "name": "Naruto Uzumaki (Sage Mode)",
  "canonical_version": "Sage Mode",
  "aliases": ["Hero of the Leaf"],
  "universe_id": "naruto",
  "universe_name": "Naruto",
  "universe_emoji": "🍥",
  "rarity": "Legendary",
  "rarity_emoji": "🟡",
  "availability": "draft_eligible",
  "draft_eligible": true,
  "dataset_version": "naruto-prod-v1",
  "artwork": {
    "url_or_ref": "https://cdn.example.com/naruto_c00.jpg",
    "source_ref": "Dattebayo API",
    "mime_type": "image/jpeg",
    "width": 512,
    "height": 512,
    "checksum": "sha:naruto_c00",
    "validation_status": "verified",
    "has_valid_ref": true
  },
  "description": "",
  "species": "human",
  "version_label": "Sage Mode",
  "has_artwork": true
}
```

If a new dataset is published between page render and button click, `get_character_detail(...)` returns `None` so stale numbered buttons can never open the wrong character.

---

## 6. On-Demand Artwork Delivery

```python
entry = coordinator.browser_service.get_internal_character_for_media(
    character_id, universe_id="naruto"
)
art = await coordinator.media_resolver.resolve_browser_artwork_async(
    coordinator.bot,
    entry,
    channel_id=coordinator.config.media_channel_id,
    bot_username=coordinator.config.bot_username,
    timeout=5.0,
)
# art.status in {"cached_file_id", "uploaded_file_id", "direct_photo", "url_fallback", "unavailable"}
```

If Telegram rejects a cached `file_id`, call `coordinator.media_resolver.invalidate_character_cache(entry)` to evict both memory LRU and persistent cache entries.
