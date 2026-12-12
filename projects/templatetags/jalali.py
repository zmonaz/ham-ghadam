from django import template

from projects.dates import format_jalali_date, format_jalali_datetime


register = template.Library()
register.filter("jalali_date", format_jalali_date)
register.filter("jalali_datetime", format_jalali_datetime)
