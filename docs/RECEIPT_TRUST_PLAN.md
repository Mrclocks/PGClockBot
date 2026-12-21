# Receipt rejection reasons and customer trust score — implementation plan

This plan is for the agent that implements the feature. Read `AGENTS.md` first; every rule there
applies (layers, tenancy, idempotency, migrations, design system, tests, lint ratchet). This plan
does not override any of it. User-facing strings are Persian; this document is English so that
identifiers and file names stay unambiguous.

## 0. Goal in one paragraph

Every customer has a **trust score per shop**. Every receipt rejection carries a **reason** from a
catalog; each reason has its own **penalty** and **duration**. A fake receipt costs the most. The
score drives the receipt-risk label, automatic approval and (later) whether card-to-card is offered.
Everything is auditable, reversible, idempotent and isolated per shop.

## 1. Decisions already made by the product owner

| Topic | Decision |
|---|---|
| Starting score of a customer | **70** (range 0–100) |
| Cross-shop signal | **Yes**, platform owner only, on platform receipts: a count of fake/reused rejections in other shops, no shop names, no details. Shops never see each other's data. |
| Automatic block on fake receipts | Implemented, **off by default** |
| Customer sees the number | **No**. Customers only see a polite message when a payment method is unavailable. |
| Rollout | Phased; phase 2 runs in **shadow mode** (score shown, nothing enforced) before phase 3 |

## 2. What exists today (build on it, do not duplicate)

- `app/services/reject_reasons.py`: ready-made reasons as **plain text lines** in the setting
  `payment_reject_reasons` (max 8, max 120 chars). The chosen text is stored in
  `Payment.review_note`; `NO_REASON_NOTE = "rejected"` when none. Cancellation requests use the same
  module (`service_cancel_reject_reasons`) — **leave cancellation behaviour unchanged.**
- `app/bot/handlers/payments.py`: `pay_reject` / `pay_reject_with_reason` / `_reject_with_reason`,
  callbacks `payrev:no:<id>`, `payrev:nr:<id>:<n>` (n = 1..8, 0 = no reason), `payrev:nx:<id>`.
  Note: `pay_reject` and `pay_reject_with_reason` read `get_all_settings(session)` **without
  `reseller_id`**, so a shop's own reason list is not used there. Fix this in phase 1 (resolve the
  shop with `payment_shop_id(payment, order)`), with a regression test.
- `app/services/orders.py::reject_payment(session, payment, reviewer_tg, note, *, bot, actor,
  sync_review_cards)`: the atomic claim `UPDATE payments SET status='rejected' WHERE status='pending'`.
  **This is the single choke point** where the trust event must be written, in the same transaction.
- Callers of `reject_payment` (all must pass a reason after phase 1):
  - `app/bot/handlers/payments.py` (reviewer card in bot)
  - `app/bot/handlers/admin.py:~611` (`order_reject_cb`)
  - `app/services/receipt_review.py::reject_receipt` (used by `app/api/miniapp_review.py`)
  - `app/api/order_review_pages.py` (~186 and ~320, web panel)
  - `app/services/table_bulk.py:~501` (bulk reject → neutral reason only)
  - `app/services/receipt_queue_clear.py:~130` (queue clear → neutral reason only)
- `app/services/receipt_risk.py`: `ReceiptRisk(level, reasons)`, `STRONG_REASONS`, `classify()`,
  settings `receipt_risk_enabled`, `receipt_risk_hold_auto_approve`. Trust becomes one more input.
- `app/services/receipts.py::_approves_at_once` / `_risk_holds`: where auto-approval is decided.
- `app/services/payment_voids.py`: voiding an approved payment; a void marked as fraud must record a
  trust event (phase 2).
- `PaymentReceiptFingerprint` (`file_unique_id`, `sha256`): duplicate-image detection; use it to
  pre-select the "reused receipt" reason.
- `BotUserShop` (`app/db/models.py`): per (user, shop) row, `shop_id IS NULL` = platform. Already
  holds per-shop `is_blocked`, `staff_note`, `color_tag`. Rows are created with
  `on_conflict_do_nothing` in `app/services/shop_membership.py` — reuse that to ensure the row exists.
- `PointsTransaction`: the existing ledger pattern (signed amount, idempotency key, reversal id).
  Mirror it.
- Permissions: `FEATURE_PERMS` in `app/services/resellers.py`.
- Bot one-tap rule: `QuickAnswer` / `ask_text` in `app/bot/nav_input.py`.
- Latest migration when this plan was written: `0181_ticket_customer_seen`. **Re-check
  `alembic/versions/` before creating yours.**

## 3. Domain model

### 3.1 Reason catalog

System reasons are **constants in code** (so a new system reason reaches every shop); a shop stores
only its overrides and its own custom reasons.

System reasons (code, Persian title, default penalty, default duration, needs confirmation):

| code | title (fa) | penalty | duration | confirm |
|---|---|---|---|---|
| `fake` | رسید جعلی یا دست‌کاری‌شده | 40 | permanent | yes |
| `reused` | رسید تکراری (قبلاً استفاده شده) | 30 | 365 days | yes |
| `not_received` | مبلغ به حساب نرسیده | 15 | 180 days | no |
| `old_receipt` | رسید قدیمی یا مربوط به قبل از سفارش | 10 | 180 days | no |
| `amount_less` | واریز کمتر از مبلغ درخواستی | 10 | 180 days | no |
| `wrong_card` | واریز به کارت اشتباه | 5 | 90 days | no |
| `name_mismatch` | نام واریزکننده مطابقت ندارد | 5 | 90 days | no |
| `unrelated_image` | تصویر نامربوط | 3 | 60 days | no |
| `unreadable` | تصویر ناخوانا | 2 | 30 days | no |
| `customer_cancel` | انصراف مشتری | 0 | — | no |
| `staff_cleanup` | پاک‌سازی صف / خطای ادمین | 0 | — | no |
| `legacy` | نامشخص (رد قدیمی) | 0 | — | — (not selectable) |

Table `receipt_reject_reasons` (shop overrides and custom reasons):

- `id`, `shop_id` (nullable = platform), `system_code` (nullable; set = override of a system reason),
  `title` (≤ 60), `customer_text` (≤ 300, validated with `safe_format`), `penalty` (0–50),
  `duration_days` (nullable = permanent; 1–730), `needs_confirmation` bool, `is_enabled` bool,
  `sort_order`, `created_at`, `updated_at`.
- Partial unique index: one override per (`shop_id`, `system_code`) where `system_code IS NOT NULL`
  (handle `shop_id IS NULL` with a second partial index, as `BotUserShop` does).
- A system reason cannot be deleted, only disabled. `legacy`, `staff_cleanup` cannot be disabled.
- At most ~20 enabled reasons per shop (keyboard size).

Migration of the existing text setting: each non-empty line of a shop's `payment_reject_reasons`
becomes a **custom reason with penalty 0** (title = the line truncated, customer_text = the line). The
old setting is no longer read for payments after phase 1 but is **not deleted** in this release
(AGENTS §8). Cancellation reasons keep using the text setting.

### 3.2 Trust ledger

Table `customer_trust_events` (append-only):

- `id`, `user_id` → `bot_users.id`, `shop_id` (nullable = platform), `kind`
  (`reject`, `approve_bonus`, `void_fraud`, `manual`, `reversal`),
  `delta` (signed int, −50..+30), `reason_code` (system code or `custom:<id>`), `reason_title`
  (snapshot), `payment_id` (nullable FK), `expires_at` (nullable = permanent),
  `reversed_event_id` (nullable FK, unique), `actor_kind` (`bot`, `web`, `mini`, `system`),
  `actor_id`, `note` (≤ 500, staff-only), `created_at`.
- **Penalty and duration are snapshotted on the event.** Editing the catalog never rewrites history.
- Idempotency: partial unique index on (`payment_id`, `kind`) where `kind IN ('reject','approve_bonus',
  'void_fraud')` and the event is not reversed; unique on `reversed_event_id`.
- Indexes: (`shop_id`, `user_id`, `created_at`), (`expires_at`) where `expires_at IS NOT NULL`.

Cache columns on `BotUserShop`: `trust_score` int NOT NULL server_default 70, `trust_level`
varchar(16) server_default `'normal'`, `trust_updated_at` timestamptz nullable.

`Payment` gets `reject_reason_code` varchar(48) nullable (keeps `review_note` for the text).

### 3.3 Score rules (`app/services/trust_score.py`)

- `score = clamp(70 + sum(delta of active, non-reversed events), 0, 100)`; active = `expires_at IS
  NULL OR expires_at > now()`.
- Approval bonus: +2 per approved receipt payment whose amount ≥ setting
  `trust_bonus_min_amount`; at most +10 per rolling 30 days; bonus events expire after 180 days.
- Levels (thresholds in settings, validated ascending): `trusted` ≥ 85, `normal` 50–84,
  `suspicious` 25–49, `risky` < 25.
- Hard caps, applied after the number:
  - any active `fake` event → level at most `suspicious`;
  - two `fake` events in the last 90 days → `risky`.
- Recompute = one aggregate SQL query per (user, shop), then
  `UPDATE bot_user_shops SET trust_score=…, trust_level=…`. Never read-modify-write in Python.
- Constants and Persian labels live at module level in this service.

## 4. Invariants (tests must prove each)

1. Reject claim and trust event are written in **one transaction**; if either fails, both roll back.
   The Telegram notice is sent only after commit.
2. Two concurrent rejections of the same payment → one rejected status, one event.
3. Reversing twice → one reversal.
4. The shop is taken from the payment (`wallet_shop_id` / `order.reseller_id`), never from input.
   A reviewer of shop B cannot reject shop A's payment, see A's scores, or use A's reasons.
5. Bulk reject, queue clear and expiry never penalise (`staff_cleanup`, delta 0).
6. Penalty outside 0–50, duration outside 1–730, `bool` or NaN numbers are refused.
7. Staff notes and reason texts are escaped everywhere (Telegram HTML, Jinja, `esc()` in JS).
8. The customer never receives the score, the staff note, or the penalty.

## 5. Permissions

Add to `FEATURE_PERMS` (deny by default, not in `DEFAULT_FEATURE_PERMS`):

- `receipt_reasons` — manage the shop's reason catalog.
- `trust_adjust` — reverse a rejection's penalty, change its reason, manual ±30 adjustment
  (note required).

Seeing the score needs only the existing receipt-review permission. Platform-owner-only data (cross-
shop signal) is gated on the platform owner check, not on a feature permission.

## 6. Phases — one pull request each, in order

Each phase must leave `dev` green and be useful on its own. Commit and push after each logical step.

### Phase 1 — Structured rejection reasons (no score yet)

Tasks:
1. Model `ReceiptRejectReason` + `Payment.reject_reason_code`; migration `NNNN_receipt_reject_reasons`
   (idempotent, downgrade keeps rows, converts text lines to custom reasons as in §3.1).
2. `app/services/receipt_reject_reasons.py`: system catalog constants, `list_reasons(session,
   shop_id)` merging overrides, `resolve_reason(session, shop_id, reason_ref)` that raises
   `ValueError` for unknown/disabled/other-shop reasons, CRUD with validation.
3. `reject_payment` gains keyword-only `reason_code: str` (required by all callers); stores it and the
   reason title in `review_note`. Keep the claim exactly as is.
4. Bot: replace the 1-digit picker with `payrev:nr:<payment_id>:<reason_id>` (≤ 64 bytes; validate
   the reason against the payment's shop). Two-step confirmation for `needs_confirmation`. When the
   receipt's fingerprint is a duplicate, show `reused` first. Remove "رد بدون دلیل" (use
   `staff_cleanup` explicitly). Fix the missing `reseller_id` noted in §2.
5. `admin.py` `order_reject_cb`, `receipt_review.reject_receipt`, Mini App endpoint (accepts
   `reason_id` in the JSON body), web panel modal in `order_review_pages.py` — all require a reason.
6. `table_bulk` and `receipt_queue_clear` pass `staff_cleanup`.
7. Customer notice: reason's `customer_text` under the shop's `payment_reject_text`, as
   `with_reason` does today. Default text for `fake` is generic and polite.
8. Catalog management UI: bot settings (picker screen, one-tap toggles, `QuickAnswer` for
   "permanent" duration) and a web settings list → detail page following `docs/DESIGN_SYSTEM.md`.
   Gated by `receipt_reasons`.

Acceptance: every rejection path records a reason code; old text reasons still appear as custom
reasons; tests for wrong-shop reason, disabled reason, duplicate rejection, escaping.

### Phase 2 — Trust ledger in shadow mode

Tasks:
1. Model `CustomerTrustEvent` + cache columns on `BotUserShop`; migration
   `NNNN_customer_trust` (all existing users start at 70; old rejections get no events).
2. `app/services/trust_score.py`: `record_rejection`, `record_approval_bonus`, `record_void_fraud`,
   `reverse_event`, `change_reason` (= reverse + new), `manual_adjust`, `recompute`, `level_for`,
   `trust_summary(session, user_id, shop_id)` for display. Ensure the `BotUserShop` row with the
   existing upsert helper.
3. Call `record_rejection` inside `reject_payment` (same transaction). Call the bonus where a receipt
   payment is approved (find the single approval choke point in `orders.py`/`payment_settlement.py`).
   Call `record_void_fraud` from `payment_voids.py` when the void reason is fraud.
4. Display: score + coloured level + last three rejection reasons on the review card (bot caption,
   web, Mini App). Customer profile "اعتماد" tab with paginated events and each expiry date.
5. Cross-shop signal for the platform owner: one aggregate query counting active `fake`/`reused`
   events of the same `user_id` in other shops; shown on platform receipts only.
6. Customer appeal: button «درخواست بررسی مجدد» under the rejection notice; one per payment, at most
   3 per user per 30 days (setting); creates a staff review item; a staff member with
   `trust_adjust` can reverse from it. Idempotent by unique (payment_id).
7. Daily job in `app/jobs/`: keyset-paginated pass over events that expired since the last run,
   recompute affected (user, shop) pairs, per-item try/except with logging.
8. **No enforcement in this phase.** Score is not read by any approval or payment-method logic.

Acceptance: invariants §4 tested; reversal restores the score; void-as-fraud lowers it; second shop
sees nothing; job is idempotent and bounded.

### Phase 3 — Consequences (enable after shadow data is reviewed)

Per-shop settings (web + bot), all with safe defaults:

- `trust_enforcement_enabled` (default off until the owner turns it on).
- `suspicious` and below: add a strong reason to `receipt_risk` (no auto-approval) and allow at most
  one open receipt payment at a time.
- `risky`: card-to-card and receipt-based methods hidden; customer sees a neutral message pointing to
  online gateway or wallet. Find where payment methods are offered and filter there via a service
  function.
- `trust_auto_block_enabled` (default **off**): two `fake` events in 90 days → block in that shop
  (`BotUserShop.is_blocked`, `blocked_reason`), recorded as an event, reversible.

Acceptance: each consequence covered by a test, including "enforcement off → no effect".

### Phase 4 — Reports and partial-payment handling

- Reports: rejection reasons distribution, riskiest customers, per-reviewer rejection rate by
  reason (to spot staff abuse). Aggregated in SQL, paginated.
- `amount_less` option «رد و شارژ کیف پول با مبلغ واقعی»: reviewer enters the received amount
  (validated, ≤ payment amount), credit through `app/services/wallet.py` with the payment's shop,
  idempotent by payment id. Separate PR if large.

## 7. Settings summary

`trust_start_score` (70), `trust_level_trusted` (85), `trust_level_normal` (50),
`trust_level_suspicious` (25), `trust_bonus_min_amount`, `trust_bonus_monthly_cap` (10),
`trust_appeals_per_month` (3), `trust_enforcement_enabled` (0), `trust_auto_block_enabled` (0).
All per shop, validated, with Persian labels and help text.

## 8. Tests to write (minimum)

Use `tests/postgres_support.py` and a fake bot; no network. Add security/isolation/wallet tests to
`scripts/security_test_manifest.txt`.

- `test_rejection_records_reason_and_penalty_once`
- `test_concurrent_rejections_record_one_event`
- `test_reason_of_another_shop_is_refused`
- `test_disabled_reason_is_refused`
- `test_bulk_reject_and_queue_clear_do_not_penalise`
- `test_catalog_edit_does_not_change_past_events`
- `test_reversal_restores_score_and_cannot_repeat`
- `test_change_reason_reverses_then_applies_new`
- `test_active_fake_caps_level_at_suspicious`
- `test_two_fakes_in_90_days_make_customer_risky`
- `test_expired_penalty_stops_counting_after_job`
- `test_approval_bonus_respects_minimum_and_monthly_cap`
- `test_void_as_fraud_lowers_score`
- `test_second_shop_cannot_read_score_or_events`
- `test_cross_shop_signal_only_for_platform_owner`
- `test_appeal_once_per_payment_and_monthly_limit`
- `test_manual_adjust_requires_permission_and_note`
- `test_hostile_reason_text_is_escaped`
- `test_out_of_range_penalty_and_duration_are_refused`
- migration test: upgrade, upgrade twice, downgrade (see
  `tests/test_customer_features.py::CustomerFeatureMigrationTests`); text reasons converted.
- Phase 3: `test_enforcement_off_has_no_effect`, `test_risky_customer_is_not_offered_card_payment`,
  `test_auto_block_off_by_default`.

## 9. Verification per PR

```bash
export TEST_DATABASE_URL=postgresql+asyncpg://user:password@127.0.0.1:5432/pgclock_test
python -m pytest tests/test_<area>.py -q
bash scripts/run_security_tests.sh
scripts/lint_changed.sh
python scripts/postgres_only_check.py
python scripts/design_check.py --details
python scripts/update_rehearsal.py
python -m pytest tests -q -p no:cacheprovider   # once, before opening the PR
```

## 10. Out of scope

- Customer-visible score or gamification.
- Sharing details between shops (only the platform-owner count in §6 phase 2).
- Image forensics / automatic fake detection.
- Changing cancellation-request rejection.
- A second panel or any panel change.
