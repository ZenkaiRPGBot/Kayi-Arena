# Kayi Arena — Current Admin Screen Previews

**Source:** Exact HTML formatting, emoji prefixes, and `InlineKeyboardButton` `style` attributes from `app/telegram/handlers/admin.py`.  
**Button Colors:** `primary` = Blue, `success` = Green, `danger` = Red, `default` = Neutral/Default.

---

## 1. Main Dashboard (`adm:dash`)

```text
⚙️ KAYI ARENA ADMIN

Bot status: Online
Uptime: 2h 14m 08s
Database: OK (ok)
Maintenance mode: OFF
Total users: 142
Active matches: 3
Pending challenges: 1
Available universes: 1
```
**Keyboard:**
- `[ 📊 Bot Statistics ]` (default) | `[ 🩺 Diagnostics ]` (default)
- `[ 🌐 Manage Universes ]` (default)
- `[ 📚 Manage Characters ]` (default)
- `[ 🖼️ Media Manager ]` (default) | `[ 🎬 Welcome Video ]` (default)
- `[ 📦 Manage Datasets ]` (default)
- `[ 🎮 Active Matches ]` (default)
- `[ 📢 Broadcast ]` (default)
- `[ 💾 Database Backup ]` (default)
- `[ 🔧 Maintenance Mode ]` (default)
- `[ 🔄 Refresh ]` (**blue**) | `[ ✖ Close ]` (**red**)

---

## 2. Statistics (`adm:stats`) & Diagnostics (`adm:diag`)

**Bot Statistics:**
```text
📊 Bot Statistics

Registered players: 142
Known private chats: 98
Known group chats: 19
Active matches: 3
Completed matches: 418
Total historical matches: 421
Open challenges: 1
```
**System Diagnostics:**
```text
🩺 System Diagnostics

Uptime: 2h 14m 08s
Python: 3.12.5 (Linux)
Transport mode: webhook
Dataset kind: production
Database integrity: OK (ok)
Maintenance mode: OFF
```
**Keyboard (both):** `[ « Back to Admin ]` (default)

---

## 3. Manage Universes (`adm:univ` / `adm:utog` / `adm:uconf`)

**List:**
```text
🌐 Manage Universes

• Naruto (naruto) — ✅ Active
• One Piece (one_piece) — ⏸ Inactive
```
- `[ Deactivate Naruto ]` (default)
- `[ Activate One Piece ]` (default)
- `[ « Back to Admin ]` (default)

**Confirmation (`adm:utog:one_piece`):**
```text
⚠️ Activate universe One Piece?
```
- `[ Confirm Activate ]` (**green**; **red** if deactivating) | `[ Cancel ]` (default)

**Result (`adm:uconf:one_piece`):**
```text
✅ Universe One Piece updated (Active).
```
- `[ « Manage Universes ]` (default)

---

## 4. Manage Characters (`adm:chars:menu` / `adm:chars` / `adm:chview`)

**Universe Selector (`adm:chars:menu`):**
```text
📚 Manage Characters

Select a universe to browse, search, filter, and review characters.
```
- `[ Naruto (236) ]` (default)
- `[ One Piece (178) ]` (default)
- `[ « Back to Admin ]` (default)

**Character Browser (`adm:chars:naruto:all:0`):**
```text
📚 Manage Characters — naruto
Total: 236 | Draft: 0 | Review: 0 | Approved: 236
Filters: Status=all | Rarity=all | Img=all | Batch=all
Matching: 236

✅ Naruto Uzumaki [Legendary] — approved
✅ Sasuke Uchiha [Legendary] — approved
...
```
- 6 rows of `[ 👤 <Name> (<Rarity[:3]>) ]` (default)
- `[ All ] [ Draft ] [ Review ] [ Approved ]` (default)
- `[ 🎲 Rarity: All ] [ 🖼️ Img: All ]` (default)
- `[ 📦 Batch: all ]` (default, `naruto` only)
- `[ 🔍 Search Name ] [ ♻️ Reset Filters ]` (default)
- `[ 📤 Submit Non-Held Drafts ]` (default) | `[ ✅ Batch Approve Review ]` (**green**)
- `[ ‹ ] [ 1/40 ] [ › ]` (default)
- `[ « Back to Admin ]` (default)

**Character Detail (`adm:chview:<cid>` — sent as new photo/text):**
```text
👤 Naruto Uzumaki (dattebayo:16)
Version: resolved | Rarity: Legendary
Status: approved | Image: verified
Power: 5
Role Fits:
  • Captain: 5
  • Strategist: 2
  ...
```
- `[ 🔁 Replace Artwork ]` (default) | `[ 📤 Submit Review ]` (**blue**) / `[ ✅ Approve ]` (**green**) / `[ ↩️ Reopen ]` (default)
- `[ « Back to Characters ]` (default)

---

## 5. Datasets (`adm:dsets` / `adm:dpub`)

```text
📦 Manage Datasets
Active bot mode: production

• Naruto — Prod: naruto-prod-v1 | Test: naruto-test-v1
• One Piece — Prod: none | Test: none
```
- `[ 🚀 Publish Prod (Naruto) ]` (**green**) | `[ 🧪 Publish Test (Naruto) ]` (**blue**)
- `[ 🚀 Publish Prod (One Piece) ]` (**green**) | `[ 🧪 Publish Test (One Piece) ]` (**blue**)
- `[ « Back to Admin ]` (default)

**Success / Error:**
- Success: `✅ Published immutable production dataset one_piece-prod-v1 (178 characters).`
- Error: `⚠️ Publication blocked: PUBLICATION_BLOCKED: ...`

---

## 6. Active Matches (`adm:matches` / `adm:mterm`)

```text
🎮 Active Matches (2)

• #m_91a2b3 — naruto (ranked, gen=1)
• #m_44c5d6 — naruto (friendly, gen=2)
```
- `[ Terminate #m_91a2b3 ]` (**red**)
- `[ « Back to Admin ]` (default)

**Confirm (`adm:mterm`):** `⚠️ Administratively terminate match #m_91a2b3?\n\nNo victory will be fabricated.` -> `[ Confirm Termination ]` (**red**) | `[ Cancel ]` (default)

---

## 7. Broadcast (`adm:bcast` -> Preview -> `adm:bsend`)

1. Prompt: `📢 Broadcast\n\nSend the broadcast message text in this private chat now, or click Cancel.` -> `[ ✖ Cancel ]` (**red**)
2. Preview: `📢 Broadcast Preview\n\n<text>\n\nTarget chats: 117\nConfirm sending this broadcast?` -> `[ ✅ Yes, Send Broadcast ]` (**green**) | `[ ✖ Cancel ]` (**red**)
3. Complete: `📢 Broadcast Complete\n\nDelivered: 114\nFailed/Blocked: 3` -> `[ « Back to Admin ]` (default)

---

## 8. Database Backup (`adm:backup`)

```text
💾 Database Backup Complete

Integrity check: OK (ok)
Snapshot: kayi_arena_state_20261201_210000.sqlite3
```
- `[ « Back to Admin ]` (default)

---

## 9. Media Manager (`adm:media` / `adm:mrev` / `adm:mprev` / `adm:mrep`) & Welcome Video (`adm:wvid`)

**Media Manager:**
```text
🖼️ Media Manager

Total characters in DB: 414
Media channel: -1001234567890
Cached / Uploaded: 236
Pending: 178 | Failed: 0
```
- `[ 🔄 Sync Images ] [ ⬆️ Upload Missing ]` (default)
- (If failed > 0: `[ 🔁 Retry Failed (N) ]` **blue**)
- `[ 👀 Review Images ] [ 📊 Media Status ]` (default)
- `[ « Back to Admin ]` (default)

**Welcome Video (`adm:wvid`):**
- `[ 📹 Set / Update Video ]` (**blue**)
- `[ 🗑️ Clear Video ]` (**red**)
- `[ « Back to Admin ]` (default)

---

## 10. Maintenance Mode (`adm:maint` / `adm:mconf`)

```text
🔧 Maintenance Mode

Current state: OFF

Enable maintenance mode?
```
- `[ Confirm Enable ]` (**red** when OFF->ON; **green** when ON->OFF) | `[ Cancel ]` (default)
