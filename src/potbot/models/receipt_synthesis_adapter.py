"""Opt-in output normalizer for the structured receipt synthesis contract only."""

from potbot.domain.errors import DomainError
from potbot.domain.serialization import canonical_json
from potbot.models.native_results import strict_object

RECEIPT_SORT_ADAPTER = "receipt-synthesis-sort-v1"


def normalize_receipt_synthesis(raw: str) -> str:
    """Sort receipt strings, retaining every value and all other fields.

    Strict parsing rejects duplicate keys, nonfinite values and malformed JSON.
    Unparseable or wrongly typed output is returned unchanged for rejection by
    the actual schema/evidence validator. This does not confer receipt authority.
    """
    try:
        value = strict_object(raw, maximum=4096)
        receipts = value.get("receipts")
        if type(receipts) is list and all(type(item) is str for item in receipts):
            value["receipts"] = sorted(receipts)
            return canonical_json(value)
    except (DomainError, ValueError, TypeError, UnicodeError):
        pass
    return raw
