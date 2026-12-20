import re
from datetime import date, datetime

from django import forms
from django.utils.html import format_html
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

    def render(self, name, value, attrs=None, renderer=None):
        input_html = super().render(name, value, attrs, renderer)
        picker_id = f"{(attrs or {}).get('id', f'id_{name}')}_calendar"
        return format_html(
            '<div class="jalali-date-control" data-jalali-date-picker '
            'data-label-title="{}" data-label-choose="{}" data-label-previous="{}" '
            'data-label-next="{}" data-label-clear="{}">'
            '{}'
            '<button class="jalali-date-trigger" type="button" aria-expanded="false" '
            'aria-controls="{}">{}</button>'
            '<section class="jalali-calendar" id="{}" role="dialog" aria-modal="false" '
            'aria-label="{}" hidden>'
            '<header class="jalali-calendar-header">'
            '<button type="button" data-calendar-previous aria-label="{}">‹</button>'
            '<h2 id="{}" data-calendar-heading aria-live="polite"></h2>'
            '<button type="button" data-calendar-next aria-label="{}">›</button>'
            '</header>'
            '<div class="jalali-calendar-weekdays" aria-hidden="true"></div>'
            '<div class="jalali-calendar-days" role="group" aria-labelledby="{}"></div>'
            '<button class="jalali-calendar-clear" type="button" data-calendar-clear>{}</button>'
            '</section>'
            '</div>',
            _('Choose a Jalali date'), _('Choose date'), _('Previous month'), _('Next month'),
            _('Clear date'), input_html, picker_id, _('Choose date'), picker_id,
            _('Choose a Jalali date'), _('Previous month'), f'{picker_id}_heading',
            _('Next month'), f'{picker_id}_heading', _('Clear date'),
        )


class JalaliDateField(forms.DateField):
    widget = JalaliDateInput
    default_error_messages = {
        "invalid": _("Enter a valid Jalali date in YYYY/MM/DD format, for example 1405/01/01."),
    }

    def __init__(self, **kwargs):
        kwargs.setdefault(
            "help_text",
            _("Optional. Choose a Jalali date or enter it as YYYY/MM/DD, for example 1405/01/01. Persian and English digits are accepted."),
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
