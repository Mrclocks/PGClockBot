"""Registers the focused PasarGuard page modules that live outside ``pg_pages``."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI

from app.api.pg_admin_edit_pages import register_pg_admin_edit_pages
from app.api.pg_admin_handover_pages import register_pg_admin_handover_pages
from app.api.pg_host_form_pages import register_pg_host_form_pages
from app.api.pg_node_form_pages import register_pg_node_form_pages
from app.api.pg_role_pages import register_pg_role_pages
from app.api.pg_template_form_pages import register_pg_template_form_pages
from app.api.pg_usage_pages import register_pg_usage_pages
from app.api.pg_user_bulk_pages import register_pg_user_bulk_pages
from app.api.pg_user_customer_pages import register_pg_user_customer_pages
from app.api.pg_user_device_pages import register_pg_user_device_pages
from app.api.pg_user_filter_pages import register_pg_user_filter_pages
from app.api.pg_user_owner_pages import register_pg_user_owner_pages
from app.api.pg_user_renew_pages import register_pg_user_renew_pages

REGISTRARS = (
    register_pg_admin_edit_pages,
    register_pg_admin_handover_pages,
    register_pg_role_pages,
    register_pg_user_owner_pages,
    register_pg_user_customer_pages,
    register_pg_user_filter_pages,
    register_pg_user_renew_pages,
    register_pg_user_device_pages,
    register_pg_user_bulk_pages,
    register_pg_usage_pages,
    register_pg_node_form_pages,
    register_pg_host_form_pages,
    register_pg_template_form_pages,
)


def register_pg_extra_pages(app: FastAPI, *, render: Callable, require_pg_perm: Callable, get_db: Callable) -> None:
    for register in REGISTRARS:
        register(app, render=render, require_pg_perm=require_pg_perm, get_db=get_db)
