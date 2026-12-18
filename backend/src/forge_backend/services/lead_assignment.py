"""Deterministic known-revenue distribution, with nulls allocated separately."""
from decimal import Decimal
import math


def known_revenue(row):
    value = row.revenue_amount
    return Decimal(str(value)) if value is not None and math.isfinite(value) and value >= 0 else None


def revenue_balanced_plan(rows, recipients):
    revenue = {recipient: Decimal(0) for recipient in recipients}
    counts = dict.fromkeys(recipients, 0)
    nulls = dict.fromkeys(recipients, 0)
    amounts = [known_revenue(row) for row in rows]
    plan = [None] * len(rows)
    for index in sorted(range(len(rows)), key=lambda i: (amounts[i] is None, -(amounts[i] or Decimal(0)), i)):
        amount = amounts[index]
        if amount is None:
            target = min(recipients, key=lambda r: (nulls[r], counts[r], revenue[r]))
            nulls[target] += 1
        else:
            target = min(recipients, key=lambda r: (revenue[r], counts[r]))
            revenue[target] += amount
        counts[target] += 1
        plan[index] = target
    return plan


def assignment_totals(rows, plan):
    totals = {}
    for row, target in zip(rows, plan):
        item = totals.setdefault(target, {"assignee_id": target, "count": 0, "known_revenue": Decimal(0), "unknown_revenue_count": 0})
        item['count'] += 1
        amount = known_revenue(row)
        if amount is None:
            item['unknown_revenue_count'] += 1
        else:
            item['known_revenue'] += amount
    return [{**item, 'known_revenue': float(item['known_revenue'])} for item in totals.values()]
