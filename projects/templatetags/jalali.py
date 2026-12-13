from django import template
from django.template.defaultfilters import stringfilter
from persiantools import digits

from projects.dates import format_jalali_date, format_jalali_datetime


register = template.Library()
register.filter("jalali_date", format_jalali_date)
register.filter("jalali_datetime", format_jalali_datetime)
register.filter("persian_digits", stringfilter(digits.en_to_fa))
