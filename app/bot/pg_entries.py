"""PasarGuard screens that the PG hub links to: editable label keys and callbacks."""

from __future__ import annotations

from app.bot.hub_entries import HubEntry

PG_HOSTS_CALLBACK = "adm:pg:hosts"
PG_INBOUNDS_CALLBACK = "adm:pg:inbounds"
PG_ADMINS_CALLBACK = "adm:pg:admins"
PG_USERS_CALLBACK = "adm:pg:users"
PG_GROUPS_CALLBACK = "adm:pg:group"
PG_TEMPLATES_CALLBACK = "adm:pg:template"
PG_NODES_CALLBACK = "adm:pg:nodes"
PG_ROLES_CALLBACK = "pgx:roles"
PG_HUB_CALLBACK = "nv:adm:pg"

PG_HOSTS = HubEntry("btn_pg_hosts", PG_HOSTS_CALLBACK, "🌐 هاست‌ها")
PG_INBOUNDS = HubEntry("btn_pg_inbounds", PG_INBOUNDS_CALLBACK, "📡 اینباندها")
PG_STATS = HubEntry("btn_pg_stats", "adm:pg:stats", "🏠 نمای کلی")
PG_USERS = HubEntry("btn_pg_users", PG_USERS_CALLBACK, "👥 کاربران")
PG_NODES = HubEntry("btn_pg_nodes", PG_NODES_CALLBACK, "🕸 نودها")
PG_GROUPS = HubEntry("btn_pg_group", PG_GROUPS_CALLBACK, "📁 گروه‌ها")
PG_TEMPLATES = HubEntry("btn_pg_template", PG_TEMPLATES_CALLBACK, "📋 تمپلیت‌ها")
PG_ADMINS = HubEntry("btn_pg_admins", PG_ADMINS_CALLBACK, "🛡 ادمین‌ها")
PG_ROLES = HubEntry("btn_pg_roles", PG_ROLES_CALLBACK, "🔐 نقش‌ها")
PG_CREATE_USER = HubEntry("btn_pg_create", "adm:pg:create", "➕ ساخت کاربر")
PG_SEARCH_USER = HubEntry("btn_pg_search", "adm:pg:search", "🔎 جستجوی کاربر")


def user_card(user_id: int) -> str:
    return f"adm:pg:u:{int(user_id)}"


def user_devices(user_id: int, *_rest: int) -> str:
    return f"pgx:d:{int(user_id)}"
