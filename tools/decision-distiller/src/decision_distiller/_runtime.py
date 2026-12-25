"""Value parsing shared by training and by exported standalone policies.

This file must stay dependency-free: :mod:`decision_distiller.export` embeds its source
verbatim into generated Python modules so they behave exactly like the trained model.
"""
from __future__ import annotations

import calendar as _calendar
import datetime as _dt
import math as _math
import re as _re

MISSING_TOKENS = {"", "na", "n/a", "null", "nan", "nil", "?", "missing"}
TRUE_TOKENS = {"true", "yes", "y", "t"}
FALSE_TOKENS = {"false", "no", "n", "f"}
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_NUM_RE = _re.compile(r"^\(?[-+]?[$€£¥]?\s*[-+]?(\d{1,3}(,\d{3})+|\d+)?(\.\d+)?([eE][-+]?\d+)?\s*%?\)?$")
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M",
                 "%Y-%m-%d %H:%M", "%m/%d/%Y", "%d.%m.%Y")


def is_missing(value):
    if value is None:
        return True
    if isinstance(value, float) and value != value:
        return True
    return isinstance(value, str) and value.strip().lower() in MISSING_TOKENS


def parse_number(value):
    """Parse 1200, "1,200.50", "$1,200", "12%" and accounting "(500)"; None if not a number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if not _math.isfinite(v):
            return None
        return 0.0 if v == 0.0 else v
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or s.startswith("(") != s.endswith(")") or not _NUM_RE.match(s) or not _re.search(r"\d", s):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(",", "").replace("%", "").strip()
    s = _re.sub(r"[$€£¥\s]", "", s)
    try:
        v = float(s)
    except ValueError:
        return None
    if not _math.isfinite(v):
        return None
    v = -v if neg else v
    return 0.0 if v == 0.0 else v


def parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        s = value.strip().lower()
        if s in TRUE_TOKENS or s == "1":
            return True
        if s in FALSE_TOKENS or s == "0":
            return False
    return None


def parse_date(value):
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) < 8:
        return None
    s = _re.sub(r"([Zz]|[+-]\d{2}:?\d{2})$", "", s)
    s = _re.sub(r"(\d{2}:\d{2}:\d{2})\.\d+$", r"\1", s)
    for fmt in _DATE_FORMATS:
        try:
            return _dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def date_features(d):
    last = _calendar.monthrange(d.year, d.month)[1]
    to_end = last - d.day
    return {"dow": DAYS[d.weekday()], "month": float(d.month), "day": float(d.day),
            "month_end": "true" if to_end <= 2 else "false",
            "quarter_end": "true" if (to_end <= 2 and d.month in (3, 6, 9, 12)) else "false",
            "days_to_month_end": float(to_end)}


def encode_value(value, column_kind, derived=None):
    """Encode one raw value for a feature of a column of the given kind."""
    if is_missing(value):
        return None
    if column_kind == "numeric":
        return parse_number(value)
    if column_kind == "boolean":
        b = parse_bool(value)
        return None if b is None else ("true" if b else "false")
    if column_kind == "date":
        d = parse_date(value)
        return None if d is None else date_features(d)[derived or "dow"]
    return str(value).strip()


def goes_left_numeric(value, threshold, missing_left):
    if value is None:
        return missing_left
    return value <= threshold


def goes_left_categorical(value, left_values, right_values, missing_left):
    if value is None:
        return missing_left
    if value in left_values:
        return True
    if value in right_values:
        return False
    return missing_left
