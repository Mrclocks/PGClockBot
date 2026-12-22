"""The daily traffic of a PasarGuard node in the bot, for a role that may see node statistics."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.pg_actor import PgContext, PgContextMiddleware
from app.bot.pg_object_forms import node_card
from app.bot.pg_screens import ROOT, Screen, show, titled
from app.bot.pg_usage_text import usage_lines
from app.services.pg_object_edit import NODE_OUT_OF_SCOPE, require_pg_action
from app.services.pg_object_scope import assert_owned_node
from app.services.pg_usage_chart import usage_query

router = Router(name="pg_node_usage_bot")
router.callback_query.middleware(PgContextMiddleware())


async def node_usage_screen(ctx: PgContext, node_id: int) -> Screen:
    actor = await ctx.page("pg_nodes")
    require_pg_action(actor.staff, "nodes", "stats")
    node = await assert_owned_node(actor.client, actor.staff, node_id)
    if node is None:
        raise ValueError(NODE_OUT_OF_SCOPE)
    answer = await actor.client.get_node_usage(node_id, **usage_query())
    return Screen(titled(f"📊 مصرف نود {node.get('name') or node_id}", usage_lines(answer)), [], node_card(node_id))


@router.callback_query(F.data.startswith(f"{ROOT}:nu:"))
async def node_usage_open(callback: CallbackQuery, ctx: PgContext) -> None:
    await show(callback, ctx, 1, node_usage_screen)
