"""Fixed choices of an outage report: the customer's internet operator and province.

Keys are short ASCII so they fit in callback data and settings; labels are what the customer
and staff read. A shop picks which of these its customers see; the lists themselves stay in code
so every shop's reports aggregate on the same keys.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class OutageChoice:
    key: str
    label: str
    # Shorter label for a three-column bot keyboard; the full label everywhere else.
    short: str = ""

    @property
    def button(self) -> str:
        return self.short or self.label


OPERATORS: tuple[OutageChoice, ...] = (
    OutageChoice("irancell", "ایرانسل"),
    OutageChoice("mci", "همراه اول"),
    OutageChoice("rightel", "رایتل"),
    OutageChoice("tci", "مخابرات (ADSL و فیبر)", "مخابرات"),
    OutageChoice("shatel", "شاتل"),
    OutageChoice("mobinnet", "مبین‌نت"),
    OutageChoice("asiatech", "آسیاتک"),
    OutageChoice("parsonline", "پارس‌آنلاین"),
    OutageChoice("hiweb", "های‌وب"),
    OutageChoice("other", "سایر"),
)
DEFAULT_OPERATOR_KEYS: tuple[str, ...] = ("irancell", "mci", "rightel", "tci", "shatel", "other")

PROVINCES: tuple[OutageChoice, ...] = (
    OutageChoice("azs", "آذربایجان شرقی", "آذربایجان ش."),
    OutageChoice("azg", "آذربایجان غربی", "آذربایجان غ."),
    OutageChoice("ard", "اردبیل"),
    OutageChoice("esf", "اصفهان"),
    OutageChoice("alb", "البرز"),
    OutageChoice("ilm", "ایلام"),
    OutageChoice("bsh", "بوشهر"),
    OutageChoice("thr", "تهران"),
    OutageChoice("chb", "چهارمحال و بختیاری", "چهارمحال"),
    OutageChoice("khj", "خراسان جنوبی", "خراسان ج."),
    OutageChoice("khr", "خراسان رضوی", "خراسان ر."),
    OutageChoice("khs", "خراسان شمالی", "خراسان ش."),
    OutageChoice("khz", "خوزستان"),
    OutageChoice("znj", "زنجان"),
    OutageChoice("smn", "سمنان"),
    OutageChoice("sib", "سیستان و بلوچستان", "سیستان"),
    OutageChoice("frs", "فارس"),
    OutageChoice("qzv", "قزوین"),
    OutageChoice("qom", "قم"),
    OutageChoice("krd", "کردستان"),
    OutageChoice("krm", "کرمان"),
    OutageChoice("ksh", "کرمانشاه"),
    OutageChoice("kbo", "کهگیلویه و بویراحمد", "کهگیلویه"),
    OutageChoice("gls", "گلستان"),
    OutageChoice("gil", "گیلان"),
    OutageChoice("lor", "لرستان"),
    OutageChoice("mzn", "مازندران"),
    OutageChoice("mrk", "مرکزی"),
    OutageChoice("hrm", "هرمزگان"),
    OutageChoice("hmd", "همدان"),
    OutageChoice("yzd", "یزد"),
)

_OPERATOR_LABELS = {choice.key: choice.label for choice in OPERATORS}
_PROVINCE_LABELS = {choice.key: choice.label for choice in PROVINCES}
_TAG_LABELS = {choice.key: choice.button for choice in (*OPERATORS, *PROVINCES)}


def operator_label(key: str) -> str:
    return _OPERATOR_LABELS.get(key, key)


def province_label(key: str) -> str:
    return _PROVINCE_LABELS.get(key, key)


def tag_label(key: str) -> str:
    """The short name of an operator or province, for tags and the staff alert."""
    return _TAG_LABELS.get(key, key)


def pick(choices: tuple[OutageChoice, ...], keys: object) -> tuple[OutageChoice, ...]:
    """The choices whose key is in ``keys``, in catalog order; unknown keys are dropped."""
    wanted = {str(key).strip().lower() for key in (keys or ())}
    return tuple(choice for choice in choices if choice.key in wanted)
