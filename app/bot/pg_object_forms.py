"""The bot's forms for PasarGuard nodes, hosts, user templates and groups; the fields of the web panel's forms."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.bot.nav_input import UNLIMITED_ANSWER
from app.bot.pg_actor import PgActor, PgContext
from app.bot.pg_entries import PG_GROUPS_CALLBACK, PG_HOSTS_CALLBACK, PG_NODES_CALLBACK, PG_TEMPLATES_CALLBACK
from app.bot.pg_forms import (
    CHECKED,
    CHOICE,
    MULTI,
    TOGGLE,
    Field,
    FormView,
    Option,
    PgForm,
    Saved,
    Section,
    register_form,
)
from app.services import pg_host_form as hosts
from app.services.pg_action_errors import NOTHING_CHANGED
from app.services.pg_core_choices import core_choices
from app.services.pg_form_numbers import RESET_STRATEGIES
from app.services.pg_inbound_list import inbound_tags
from app.services.pg_node_form import CONNECTION_TYPES, FINGERPRINT, new_node_values, node_form_values
from app.services.pg_object_edit import (
    create_host,
    create_node,
    create_template,
    edit_host,
    edit_node,
    edit_template,
    load_group,
    load_host,
    load_node,
    load_template,
    node_certificate_optional,
    require_pg_action,
    save_group,
)
from app.services.pg_template_form import ENABLED_MARKER, GROUP_FIELD_PREFIX, TemplateValues, template_group_choices, template_values

KEEP_CURRENT = "بدون تغییر"
NOT_GIVEN = "وارد نشده"
GIGABYTES, DAYS, SECONDS = "گیگ", "روز", "ثانیه"
FROM_INBOUND = "مقدار اینباند"
LIST_HINT = "چند مقدار را با ویرگول جدا کنید"
TAG_PREFIX = "tag_"
NODE_NEEDS = "نام، آدرس، هسته و کلید API لازم است؛ بقیه مقدار پیش‌فرض دارند."
NODE_NEEDS_CERTIFICATE = "نام، آدرس، هسته، کلید API و گواهی سرور لازم است؛ بقیه مقدار پیش‌فرض دارند."


def options_of(pairs: Iterable[tuple[str, str]]) -> tuple[Option, ...]:
    return tuple(Option(value, label) for value, label in pairs)


def same_options(values: Iterable[str]) -> tuple[Option, ...]:
    return options_of((value, value) for value in values)


def checked(is_on: bool) -> str:
    return CHECKED if is_on else ""


def node_card(node_id: int) -> str:
    return f"adm:pg:n:{node_id}"


async def _node_fields(actor: PgActor, values: dict[str, str], *, no_key: str = KEEP_CURRENT) -> tuple[Section, ...]:
    cores = await core_choices(actor.client, actor.staff)
    core = (
        Field("core_config_id", "هسته", CHOICE, options_of((str(core.id), core.name) for core in cores))
        if cores else Field("core_config_id", "شناسهٔ هسته", hint="فهرست هسته‌ها در دسترس نیست؛ شناسه را از پاسارگارد وارد کنید")
    )
    fingerprint = (
        (Field(FINGERPRINT, "اثر انگشت گواهی", hint="SHA-256 گواهی نود؛ اگر پر باشد به‌جای گواهی سرور بررسی می‌شود",
               empty=NOT_GIVEN, can_clear=True),)
        if FINGERPRINT in values else ()
    )
    return (
        Section("📍 نشانی", (
            Field("name", "نام"), Field("address", "آدرس"), Field("port", "پورت نود"), Field("api_port", "پورت API"),
        )),
        Section("🔌 اتصال", (
            core, Field("connection_type", "نوع اتصال", CHOICE, same_options(CONNECTION_TYPES)),
            Field("keep_alive", "زنده نگه‌داشتن", unit=SECONDS),
        )),
        Section("📊 مصرف", (
            Field("usage_coefficient", "ضریب مصرف", hint="مصرف کاربر روی این نود در این عدد ضرب می‌شود"),
            Field("data_limit_gb", "سقف مصرف نود", unit=GIGABYTES, quick=(UNLIMITED_ANSWER,)),
            Field("data_limit_reset_strategy", "ریست دوره‌ای مصرف", CHOICE, options_of(RESET_STRATEGIES.items())),
        )),
        Section("🔑 کلید و گواهی", (
            Field("api_key", "کلید API نود", is_secret=True, empty=no_key, can_clear=True),
            Field("server_ca", "گواهی سرور", is_secret=True, empty=no_key, can_clear=True),
            *fingerprint,
        )),
    )


async def _new_node_view(actor: PgActor) -> FormView:
    values = new_node_values(certificate_optional=await node_certificate_optional(actor.client))
    sections = await _node_fields(actor, values, no_key=NOT_GIVEN)
    core = sections[1].fields[0]
    if len(core.options) == 1:
        values[core.name] = core.options[0].value
    return FormView("نود تازه", values, sections, PG_NODES_CALLBACK, save_label="✅ ساخت نود",
                    note=NODE_NEEDS if FINGERPRINT in values else NODE_NEEDS_CERTIFICATE)


async def _load_node(ctx: PgContext, node_id: int) -> FormView:
    actor = await ctx.page("pg_nodes")
    if not node_id:
        require_pg_action(actor.staff, "nodes", "create")
        return await _new_node_view(actor)
    node = await load_node(actor.client, actor.staff, node_id)
    values = node_form_values(node)
    return FormView("ویرایش نود", values, await _node_fields(actor, values), node_card(node_id))


async def _save_node(ctx: PgContext, node_id: int, values: dict[str, str]) -> Saved:
    actor = await ctx.page("pg_nodes")
    if not node_id:
        await create_node(actor.client, actor.staff, values)
        return Saved("نود ساخته شد")
    return Saved("نود ذخیره شد" if await edit_node(actor.client, actor.staff, node_id, values) else NOTHING_CHANGED)


def host_form_values(shown: hosts.HostValues) -> dict[str, str]:
    """A host under the field names the web form posts."""
    return {
        hosts.FULL_FORM_MARKER: CHECKED, "remark": shown.remark, "address": ",".join(shown.addresses),
        "port": shown.port, "priority": shown.priority, "inbound_tag": shown.inbound_tag, "security": shown.security,
        "sni": ",".join(shown.sni), "http_host": ",".join(shown.hosts), "path": shown.path,
        "fingerprint": shown.fingerprint, "xhttp_mode": shown.xhttp_mode,
        "websocket_heartbeat": shown.websocket_heartbeat, "grpc_multi_mode": checked(shown.grpc_multi_mode),
        "tcp_http_header": checked(shown.tcp_header == "http"),
        **{name: checked(shown.switches.get(name, False)) for name in hosts.SWITCHES},
        **{f"status_{status}": checked(status in shown.statuses) for status in hosts.USER_STATUSES},
        **{f"alpn_{name}": checked(name in shown.alpn) for name in hosts.ALPN},
    }


def _invalid_settings_section(shown: hosts.HostValues) -> tuple[Section, ...]:
    if not shown.invalid_settings:
        return ()
    return (Section("⚠️ تنظیم‌های نامعتبر", (Field(hosts.DROP_INVALID_MARKER, hosts.DROP_INVALID_LABEL, TOGGLE),)),)


def _host_fields(tags: list[str]) -> tuple[Section, ...]:
    default = Option("", "پیش‌فرض")
    return (
        Section("🏷 مشخصات", (
            Field("remark", "عنوان", hint="نامی که مشتری در برنامه‌اش می‌بیند"),
            Field("address", "آدرس‌ها", hint=LIST_HINT),
            Field("port", "پورت", empty="پورت اینباند", can_clear=True),
            Field("priority", "اولویت", hint="ترتیب نمایش در اشتراک"),
            Field("inbound_tag", "اینباند", CHOICE, same_options(tags)),
            Field("statuses", "نمایش برای کاربران", MULTI, empty="همهٔ کاربران",
                  options=options_of((f"status_{key}", label) for key, label in hosts.USER_STATUSES.items())),
        )),
        Section("🔒 امنیت", (
            Field("security", "رمزنگاری", CHOICE, options_of(hosts.SECURITIES.items())),
            Field("sni", "SNI", hint=LIST_HINT, empty=FROM_INBOUND, can_clear=True),
            Field("fingerprint", "اثر انگشت TLS", CHOICE, (default, *same_options(hosts.FINGERPRINTS))),
            Field("alpn", "ALPN", MULTI, options_of((f"alpn_{name}", name) for name in hosts.ALPN), empty="پیش‌فرض"),
            Field("allowinsecure", "پذیرش گواهی نامعتبر", TOGGLE, hint="اتصال مشتری را در برابر شنود ناامن می‌کند"),
        )),
        Section("📨 درخواست", (
            Field("http_host", "Host", hint=LIST_HINT, empty=FROM_INBOUND, can_clear=True),
            Field("path", "Path", empty=FROM_INBOUND, can_clear=True),
            Field("use_sni_as_host", "استفاده از SNI به‌جای Host", TOGGLE),
            Field("random_user_agent", "User-Agent تصادفی", TOGGLE),
        )),
        Section("🚚 ترابری", (
            Field("xhttp_mode", "حالت XHTTP", CHOICE, (default, *same_options(hosts.XHTTP_MODES))),
            Field("websocket_heartbeat", "ضربان وب‌سوکت", unit=SECONDS, empty="پیش‌فرض", can_clear=True),
            Field("grpc_multi_mode", "حالت چندتایی gRPC", TOGGLE),
            Field("tcp_http_header", "سربرگ HTTP برای TCP", TOGGLE),
        )),
    )


async def _load_host(ctx: PgContext, host_id: int) -> FormView:
    actor = await ctx.page("pg_hosts")
    if host_id:
        shown = hosts.host_values(await load_host(actor.client, actor.staff, host_id))
    else:
        require_pg_action(actor.staff, "hosts", "create")
        shown = hosts.HostValues()
    fields = _host_fields(await inbound_tags(actor.client))
    if host_id:
        note = hosts.invalid_settings_text(shown.invalid_settings) if shown.invalid_settings else ""
        return FormView("ویرایش هاست", host_form_values(shown), (*_invalid_settings_section(shown), *fields),
                        f"adm:pg:h:{host_id}", note=note)
    return FormView("هاست تازه", host_form_values(shown), fields, PG_HOSTS_CALLBACK, save_label="✅ ساخت هاست")


async def _save_host(ctx: PgContext, host_id: int, values: dict[str, str]) -> Saved:
    actor = await ctx.page("pg_hosts")
    if host_id:
        await edit_host(ctx.session, actor.client, actor.staff, host_id, values)
        return Saved("هاست ذخیره شد")
    await create_host(ctx.session, actor.client, actor.staff, values)
    return Saved("هاست ساخته شد")


def template_form_values(shown: TemplateValues, offered: set[int]) -> dict[str, str]:
    """A template under the field names the web form posts; a group that is not offered is not part of the form."""
    limit = shown.devices.limit
    return {
        ENABLED_MARKER: CHECKED, "is_enabled": checked(shown.is_enabled), "name": shown.name,
        "data_limit_gb": shown.volume_gb, "expire_days": shown.period_days,
        "data_limit_reset_strategy": shown.reset_period,
        "start_policy": "first_connect" if shown.on_first_connect else "purchase",
        "first_connect_wait_days": shown.wait_days, "hwid_policy": shown.devices.policy.value,
        "hwid_limit": "" if limit is None else str(limit), "username_prefix": shown.prefix,
        "username_suffix": shown.suffix,
        **{f"{GROUP_FIELD_PREFIX}{group_id}": str(group_id) for group_id in shown.group_ids & offered},
    }


def _template_fields(groups: list[dict[str, Any]]) -> tuple[Section, ...]:
    affix_hint = "حرف انگلیسی، عدد و - _ @ . ؛ حداکثر ۲۰ نویسه"
    return (
        Section("🏷 مشخصات", (
            Field("name", "نام"),
            Field("is_enabled", "فعال", TOGGLE, hint="با قالب غیرفعال کاربر تازه ساخته نمی‌شود"),
            Field("groups", "گروه‌ها", MULTI, tuple(
                Option(f"{GROUP_FIELD_PREFIX}{group['id']}", str(group.get("name") or group["id"]), on=str(group["id"]))
                for group in groups
            )),
            Field("username_prefix", "پیشوند نام کاربری", hint=affix_hint, can_clear=True),
            Field("username_suffix", "پسوند نام کاربری", hint=affix_hint, can_clear=True),
        )),
        Section("📦 حجم و مدت", (
            Field("data_limit_gb", "حجم", unit=GIGABYTES, quick=(UNLIMITED_ANSWER,)),
            Field("expire_days", "مدت", unit=DAYS, quick=(UNLIMITED_ANSWER,)),
            Field("data_limit_reset_strategy", "ریست دوره‌ای مصرف", CHOICE, options_of(RESET_STRATEGIES.items())),
            Field("start_policy", "شروع زمان سرویس", CHOICE,
                  options_of((("purchase", "از لحظهٔ ساخت"), ("first_connect", "از اولین اتصال")))),
            Field("first_connect_wait_days", "حداکثر انتظار برای اتصال", unit=DAYS, empty="بدون سقف", can_clear=True,
                  when=("start_policy", ("first_connect",))),
        )),
        Section("🖥 دستگاه", (
            Field("hwid_policy", "سقف دستگاه", CHOICE,
                  options_of((("panel", "پیش‌فرض پنل"), ("limit", "تعداد مشخص"), ("unlimited", "نامحدود")))),
            Field("hwid_limit", "تعداد دستگاه", when=("hwid_policy", ("limit",))),
        )),
    )


async def _load_template(ctx: PgContext, template_id: int) -> FormView:
    actor = await ctx.page("pg_templates")
    if template_id:
        shown = template_values(await load_template(actor.client, actor.staff, template_id))
    else:
        require_pg_action(actor.staff, "templates", "create")
        shown = TemplateValues()
    groups = await template_group_choices(actor.client, actor.staff)
    fields, values = _template_fields(groups), template_form_values(shown, {int(group["id"]) for group in groups})
    if template_id:
        return FormView("ویرایش قالب", values, fields, PG_TEMPLATES_CALLBACK)
    return FormView("قالب تازه", values, fields, PG_TEMPLATES_CALLBACK, save_label="✅ ساخت قالب")


async def _save_template(ctx: PgContext, template_id: int, values: dict[str, str]) -> Saved:
    actor = await ctx.page("pg_templates")
    if template_id:
        saved = await edit_template(ctx.session, actor.client, actor.staff, template_id, values)
        return Saved("قالب ذخیره شد" if saved else NOTHING_CHANGED)
    await create_template(ctx.session, actor.client, actor.staff, values)
    return Saved("قالب ساخته شد")


async def _load_group(ctx: PgContext, group_id: int) -> FormView:
    actor = await ctx.page("pg_groups")
    if group_id:
        group = await load_group(actor.client, actor.staff, group_id)
    else:
        require_pg_action(actor.staff, "groups", "create")
        group = {}
    tags = await inbound_tags(actor.client)
    fields = [
        Field("name", "نام"),
        Field("inbounds", "اینباندها", MULTI, tuple(Option(f"{TAG_PREFIX}{tag}", tag, on=tag) for tag in tags)),
    ]
    if group_id:
        fields.append(Field("is_enabled", "فعال", TOGGLE))
    values = {"name": str(group.get("name") or ""), "is_enabled": checked(not group.get("is_disabled")),
              **{f"{TAG_PREFIX}{tag}": tag for tag in group.get("inbound_tags") or [] if tag in tags}}
    title, label = ("ویرایش گروه", "✅ ذخیره") if group_id else ("گروه تازه", "✅ ساخت گروه")
    return FormView(title, values, (Section("مشخصات", tuple(fields)),), PG_GROUPS_CALLBACK, save_label=label)


async def _save_group(ctx: PgContext, group_id: int, values: dict[str, str]) -> Saved:
    actor = await ctx.page("pg_groups")
    tags = [value for name, value in values.items() if name.startswith(TAG_PREFIX) and value]
    await save_group(ctx.session, actor.client, actor.staff, group_id or None, name=values["name"], tags=tags,
                     is_disabled=not values["is_enabled"])
    return Saved("گروه ذخیره شد" if group_id else "گروه ساخته شد")


NODE_FORM = register_form(PgForm("node", _load_node, _save_node))
HOST_FORM = register_form(PgForm("host", _load_host, _save_host))
TEMPLATE_FORM = register_form(PgForm("tpl", _load_template, _save_template))
GROUP_FORM = register_form(PgForm("grp", _load_group, _save_group))
