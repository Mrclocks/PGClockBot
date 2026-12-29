"""How the note of an order brought from another bot starts; it says what the order bought."""

from __future__ import annotations

PURCHASE_NOTE_PREFIX = "migrated:purchase:"
RENEWAL_NOTE_PREFIX = "migrated:renewal:"
ADDON_NOTE_PREFIX = "migrated:addon:"
# Bought for a price the old bot never kept.
UNPRICED_NOTE_PREFIX = "migrated:unpriced:"
