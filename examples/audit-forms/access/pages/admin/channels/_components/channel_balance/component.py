from access.services import audit_totals

from next import component


component.defer("load")


@component.context("channels")
def channels() -> list[dict[str, str | int]]:
    """Return each audit channel with its rows and its share of the log in percent."""
    totals = audit_totals(kind="")
    rows = sum(totals.values())
    return [
        {"name": name, "rows": count, "share": round(100 * count / rows) if rows else 0}
        for name, count in totals.items()
    ]
