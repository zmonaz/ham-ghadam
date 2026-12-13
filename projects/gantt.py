from datetime import timedelta
from math import ceil

from django.core.paginator import Paginator

from .models import Task


PRINT_DAYS = 14
# A valid pair of dates can span millennia. Bound each HTML document separately.
PERIODS_PER_DOCUMENT = 260


def _ticks(time_range, offsets):
    return [
        {"offset": offset, "date": time_range["start_date"] + timedelta(days=offset)}
        for offset in offsets
    ]


def gantt_ticks(time_range):
    if not time_range["day_count"]:
        return []
    # Limit the screen ruler to a year's worth of labels while keeping both endpoints.
    last_offset = time_range["day_count"] - 1
    step = max(1, ceil(last_offset / 365))
    return _ticks(time_range, (*range(0, last_offset, step), last_offset))


def _print_rows(tasks, days):
    for task in tasks:
        if task["start_offset_days"] >= days.stop:
            break
        if task["end_offset_days"] < days.start:
            continue

        # Slice the service's bar at the paper edges, keeping the original task intact.
        offset = task["start_offset_days"] - days.start
        start = max(0, offset)
        stop = offset + task["duration_days"]
        yield {
            "task": task,
            "before": days[:start],
            "span": len(days[start:stop]),
            "after": days[stop:],
        }


def gantt_documents(time_range):
    starts = range(0, time_range["day_count"], PRINT_DAYS)
    return Paginator(starts, PERIODS_PER_DOCUMENT)


def gantt_print_context(data, part_number=1):
    """Lay out a visible schedule in equal-width strips, one column per day."""
    time_range = data["time_range"]
    columns = min(PRINT_DAYS, time_range["day_count"])
    part = gantt_documents(time_range).get_page(part_number)
    periods = []
    for start in part:
        days = range(start, min(start + PRINT_DAYS, time_range["day_count"]))
        periods.append({
            "ticks": _ticks(time_range, days),
            "rows": list(_print_rows(data["scheduled_tasks"], days)),
            "unused_days": columns - len(days),
        })
    return {
        **data,
        "periods": periods,
        "part": part,
        "task_statuses": Task.Status.choices,
        "print_days": columns,
    }
