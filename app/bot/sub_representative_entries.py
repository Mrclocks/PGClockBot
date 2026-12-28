"""Callback names of the sub-representative screens, free of handler imports."""

from __future__ import annotations

# The name of the screen this one replaced, so buttons in older messages keep working.
PANEL_CALLBACK = "res:cp"
CHILD_PREFIX = "rkid"
# The packages a representative offers its sub-representatives.
PACKAGES_CALLBACK = "rkpk"
# What customers asked the representative for, and how it sells that.
REQUESTS_CALLBACK = "srq"
SALES_CALLBACK = "srs"
TERMS_CALLBACK = "srst"
