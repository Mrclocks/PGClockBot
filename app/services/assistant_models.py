"""The AI models a shop connected: their sealed keys, roles and test results."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import AssistantModel
from app.py_compat import StrEnum
from app.services.assistant_providers import ModelTarget, build_target, preset_of
from app.services.secret_box import decrypt_secret, encrypt_secret

MODELS_MAX = 10
NOT_FOUND = "این مدل پیدا نشد."
NOT_TESTED = "این مدل تست را قبول نشده و نمی‌تواند دستیار اصلی یا بکاپ باشد."
TOO_MANY = "حداکثر ۱۰ مدل می‌شود ذخیره کرد؛ اول یکی را حذف کنید."
TRY_AGAIN = "هم‌زمان تغییر دیگری ثبت شد؛ دوباره امتحان کنید."
KEY_UNREADABLE = "کلید این مدل قابل خواندن نیست؛ مدل را حذف کنید و دوباره بسازید."


class ModelRole(StrEnum):
    MAIN = "main"
    BACKUP = "backup"


ROLE_LABELS: dict[ModelRole, str] = {ModelRole.MAIN: "اصلی", ModelRole.BACKUP: "بکاپ"}


@dataclass(frozen=True, slots=True)
class ModelRow:
    """A saved model as the settings page and the bot show it; the key is not part of it."""

    id: int
    provider_label: str
    model_name: str
    role: str
    role_label: str
    tools_ok: bool
    report: str


def _in_shop(shop_id: int | None) -> ColumnElement[bool]:
    return AssistantModel.shop_id.is_(None) if shop_id is None else AssistantModel.shop_id == int(shop_id)


def _row(model: AssistantModel) -> ModelRow:
    role = model.role or ""
    return ModelRow(
        int(model.id), preset_of(model.provider).label, model.model_name, role,
        ROLE_LABELS[ModelRole(role)] if role else "بدون نقش", bool(model.tools_ok), model.test_report,
    )


async def list_rows(session: AsyncSession, *, shop_id: int | None) -> list[ModelRow]:
    """Main first, then backup, then the unused ones."""
    models = await session.scalars(select(AssistantModel).where(_in_shop(shop_id)).order_by(AssistantModel.id).limit(MODELS_MAX))
    order = {ModelRole.MAIN.value: 0, ModelRole.BACKUP.value: 1}
    return sorted((_row(model) for model in models), key=lambda row: order.get(row.role, 2))


def target_of(model: AssistantModel) -> ModelTarget:
    key = decrypt_secret(model.api_key_encrypted)
    if not key:
        raise ValueError(KEY_UNREADABLE)
    custom_url = model.base_url if preset_of(model.provider).is_custom else ""
    return build_target(model.provider, model.model_name, key, custom_url=custom_url)


async def load_targets(session: AsyncSession, *, shop_id: int | None) -> list[ModelTarget]:
    """The main model, then the backup; a model without a passed test or a readable key is left out."""
    models = {
        str(model.role): model
        for model in await session.scalars(
            select(AssistantModel).where(_in_shop(shop_id), AssistantModel.role.is_not(None), AssistantModel.tools_ok.is_(True))
        )
    }
    targets = []
    for role in ModelRole:
        if role.value in models:
            try:
                targets.append(target_of(models[role.value]))
            except ValueError:
                continue
    return targets


async def _find(session: AsyncSession, model_id: int, shop_id: int | None) -> AssistantModel:
    model = await session.scalar(select(AssistantModel).where(AssistantModel.id == model_id, _in_shop(shop_id)))
    if model is None:
        raise ValueError(NOT_FOUND)
    return model


async def load_target(session: AsyncSession, model_id: int, *, shop_id: int | None) -> ModelTarget:
    return target_of(await _find(session, model_id, shop_id))


async def _give_role(session: AsyncSession, model: AssistantModel, role: ModelRole | None) -> None:
    """Move ``role`` to ``model``; the model that had it stays saved without a role."""
    if role is not None:
        if not model.tools_ok:
            raise ValueError(NOT_TESTED)
        await session.execute(
            update(AssistantModel).where(_in_shop(model.shop_id), AssistantModel.role == role.value).values(role=None)
        )
    model.role = role.value if role else None
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise ValueError(TRY_AGAIN) from None


async def _free_role(session: AsyncSession, shop_id: int | None) -> ModelRole | None:
    taken = set(await session.scalars(select(AssistantModel.role).where(_in_shop(shop_id), AssistantModel.role.is_not(None))))
    return next((role for role in ModelRole if role.value not in taken), None)


async def add_model(
    session: AsyncSession, target: ModelTarget, *, shop_id: int | None, tools_ok: bool, report: str
) -> ModelRow:
    """Save a tested model; one that passed takes the first free role, main before backup."""
    count = await session.scalar(select(func.count()).select_from(AssistantModel).where(_in_shop(shop_id)))
    if int(count or 0) >= MODELS_MAX:
        raise ValueError(TOO_MANY)
    model = AssistantModel(
        shop_id=shop_id, provider=target.preset.key, base_url=target.base_url, model_name=target.model_name,
        api_key_encrypted=encrypt_secret(target.api_key), tools_ok=tools_ok, test_report=report,
    )
    role = await _free_role(session, shop_id) if tools_ok else None
    session.add(model)
    await _give_role(session, model, role)
    return _row(model)


async def save_test(
    session: AsyncSession, model_id: int, target: ModelTarget, *, shop_id: int | None, tools_ok: bool, report: str
) -> None:
    """Keep a repeated test's result and the format it passed in; a model that no longer passes loses its role."""
    model = await _find(session, model_id, shop_id)
    model.provider, model.base_url = target.preset.key, target.base_url
    model.tools_ok, model.test_report = tools_ok, report
    if not tools_ok:
        model.role = None
    await session.commit()


async def set_role(session: AsyncSession, model_id: int, role: ModelRole, *, shop_id: int | None) -> None:
    await _give_role(session, await _find(session, model_id, shop_id), role)


async def delete_model(session: AsyncSession, model_id: int, *, shop_id: int | None) -> None:
    """Delete the model with its key; when it was the main one, a backup takes its place."""
    model = await _find(session, model_id, shop_id)
    was_main = model.role == ModelRole.MAIN.value
    await session.delete(model)
    await session.flush()
    if was_main:
        await session.execute(
            update(AssistantModel).where(_in_shop(shop_id), AssistantModel.role == ModelRole.BACKUP.value)
            .values(role=ModelRole.MAIN.value)
        )
    await session.commit()
