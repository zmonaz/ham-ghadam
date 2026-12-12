from django import template

from projects.dates import format_jalali_date


register = template.Library()
register.filter("jalali_date", format_jalali_date)
