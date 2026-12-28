"""How many days before its end each subscription is warned: the owner's choice, or its representative's below it."""

from __future__ import annotations

from sqlalchemy import Integer, String, case, cast, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerProfile, ResellerSetting
from app.services.child_sales_fields import CHILD_SALES_DEFAULTS, WARN_KEY
from app.services.org_principals import DEPTH_TWO
from app.services.representative_plan_fields import END_WARN_CHOICES
from app.services.representative_plan_settings import end_warning_days

_CHOICES = tuple(value for value, _label in END_WARN_CHOICES)


async def warning_days_column(session: AsyncSession) -> ColumnElement[int]:
    """The days of each ``PgAdminSubscription`` row, to compare in the same query; 0 is never."""
    owner_days = await end_warning_days(session)
    child, parent = aliased(OrgPrincipal), aliased(OrgPrincipal)
    child_shop, parent_shop = aliased(ResellerProfile), aliased(ResellerProfile)
    chosen = func.coalesce(ResellerSetting.value, literal(CHILD_SALES_DEFAULTS[WARN_KEY], String))
    of_parent = (
        select(cast(case((chosen.in_(_CHOICES), chosen), else_=CHILD_SALES_DEFAULTS[WARN_KEY]), Integer))
        .select_from(child_shop)
        .join(child, child.reseller_profile_id == child_shop.id)
        .join(parent, parent.id == child.parent_id)
        .join(parent_shop, parent_shop.id == parent.reseller_profile_id)
        .outerjoin(
            ResellerSetting, (ResellerSetting.reseller_user_id == parent_shop.user_id) & (ResellerSetting.key == WARN_KEY)
        )
        .where(
            child_shop.pg_admin_username == PgAdminSubscription.pg_username, child.depth == DEPTH_TWO,
            child_shop.shares_parent_package.is_(True),
        )
        .limit(1).correlate(PgAdminSubscription).scalar_subquery()
    )
    return func.coalesce(of_parent, owner_days)
