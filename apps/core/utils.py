import calendar
import os
import uuid
from datetime import date, timedelta
from decimal import Decimal


def employee_photo_path(instance, filename):
    """upload_to for Employee.photo -> media/employee_photos/<random>.jpg"""
    ext = os.path.splitext(filename)[1].lower()
    return f"employee_photos/{uuid.uuid4().hex}{ext}"


def get_month_range(year, month):
    """Return (first_day, last_day) of the given month."""
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def count_working_days(start_date, end_date, holidays=None):
    """Count Mon-Fri days between two dates (inclusive), skipping holidays."""
    if end_date < start_date:
        return 0
    holidays = set(holidays or [])
    total = 0
    current = start_date
    while current <= end_date:
        if current.weekday() < 5 and current not in holidays:
            total += 1
        current += timedelta(days=1)
    return total


def format_inr(amount):
    """Format a number in Indian grouping: 1234567.5 -> ₹12,34,567.50"""
    amount = Decimal(amount or 0).quantize(Decimal("0.01"))
    sign = "-" if amount < 0 else ""
    integer, _, decimals = f"{abs(amount):.2f}".partition(".")

    if len(integer) > 3:
        head, tail = integer[:-3], integer[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        integer = ",".join(parts + [tail])

    return f"{sign}₹{integer}.{decimals}"