import re
from datetime import date, datetime

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from persiantools import digits
from persiantools.jdatetime import JalaliDate


MIN_JALALI_DATE = JalaliDate.min.to_gregorian()
MAX_JALALI_DATE = JalaliDate.max.to_gregorian()


def _local_date(value):
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.date()
    return value


def format_jalali_date(value):
    if value is None:
        return ""
    return digits.en_to_fa(JalaliDate(_local_date(value)).strftime("%Y/%m/%d", locale="en"))


def format_jalali_datetime(value):
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    return f"{format_jalali_date(value)} {digits.en_to_fa(value.strftime('%H:%M'))}"


def parse_jalali_date(value):
    if not isinstance(value, str):
        raise ValueError("Expected a Jalali date string.")
    value = digits.fa_to_en(value.strip())
    if not re.fullmatch(r"[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}", value):
        raise ValueError("Expected a Jalali date in YYYY/MM/DD format.")
    return JalaliDate(*(int(part) for part in value.split("/"))).to_gregorian()


class JalaliDateInput(forms.TextInput):
    def __init__(self, attrs=None):
        super().__init__({
            "dir": "ltr",
            "placeholder": "1405/01/01",
            "autocomplete": "off",
            "spellcheck": "false",
            **(attrs or {}),
        })


class JalaliDateField(forms.DateField):
    widget = JalaliDateInput
    default_error_messages = {
        "invalid": _("Enter a valid Jalali date in YYYY/MM/DD format, for example 1405/01/01."),
    }

    def __init__(self, **kwargs):
        kwargs.setdefault(
            "help_text",
            _("Optional. Enter a Jalali date as YYYY/MM/DD, for example 1405/01/01. Persian and English digits are accepted."),
        )
        super().__init__(**kwargs)

    def to_python(self, value):
        if isinstance(value, str):
            value = value.strip()
        if value is None or value == "":
            return None
        if isinstance(value, date):
            return _local_date(value)
        try:
            return parse_jalali_date(value)
        except (ValueError, TypeError):
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid")

    def prepare_value(self, value):
        if isinstance(value, date):
            return format_jalali_date(value)
        return value
