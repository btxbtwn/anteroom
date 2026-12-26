"""Copy Item Details measurements into Depop and apply marketplace edits."""

from __future__ import annotations

import math
import re
from typing import Any

from anteroom.services.general_measurements import active_garment, stored_measurements

# Anteroom key → Depop id and the labels a form row might use.
DEPOP_MEASUREMENT_FIELDS: tuple[dict[str, Any], ...] = (
    {"id": "pit_to_pit", "keys": ("pitToPit",), "labels": ("Pit to pit", "Pit to Pit", "Chest", "Bust")},
    {"id": "length", "keys": ("length",), "labels": ("Length", "Body length")},
    {"id": "sleeve", "keys": ("sleeve",), "labels": ("Sleeve", "Sleeve length")},
    {"id": "waist", "keys": ("waist",), "labels": ("Waist",)},
    {"id": "rise", "keys": ("rise",), "labels": ("Rise",)},
    {"id": "inseam", "keys": ("inseam",), "labels": ("Inseam", "Inside leg")},
    {"id": "leg_opening", "keys": ("legOpening",), "labels": ("Leg opening", "Hem")},
    {"id": "hip", "keys": ("hip",), "labels": ("Hip", "Hips")},
)
_PATH = "depop_specifics.measurements"
INPUTS_PATH = "depop_specifics.measurementInputs"
# The amounts depop-native.js accepts: a decimal or a mixed fraction, optionally in inches or cm.
_AMOUNT_RE = re.compile(
    r'^(?:(?:([0-9]+)[ -])?([0-9]+)/([0-9]+)|([0-9]+(?:\.[0-9]+)?|\.[0-9]+))'
    r'\s*(?:cm|inches|inch|in\.?|["″])?$',
    re.IGNORECASE,
)


def is_positive_measurement(value: object) -> bool:
    """Whether Depop's sender reads this as a positive length (``24.5"``, ``61 cm``, ``24 1/2 in``)."""
    if isinstance(value, bool):
        return False
    match = _AMOUNT_RE.match(str(value).strip())
    if not match:
        return False
    if match.group(4) is not None:
        amount = float(match.group(4))
    else:
        denom = int(match.group(3))
        if denom <= 0:
            return False
        amount = int(match.group(1) or 0) + int(match.group(2)) / denom
    return math.isfinite(amount) and amount > 0


def invalid_measurements(listing: dict) -> list[dict[str, str]]:
    """Filled measurement rows of the listing's Depop category that Depop's sender would refuse.

    Mirrors ``depopMeasurementFields``: only the category's own measurements are
    sent, and an empty row is left out rather than refused.
    """
    from anteroom.services.depop_form import catalog

    specifics = listing.get("depop_specifics")
    direct = listing.get("direct_category_ids")
    category = str(direct.get("depop") or "").strip() if isinstance(direct, dict) else ""
    if not isinstance(specifics, dict) or not category:
        return []
    inputs = measurement_inputs(specifics)
    if not inputs:
        return []
    form_catalog = catalog()
    labels = form_catalog["measurement_labels"]
    found = []
    for measurement in form_catalog["product_measurements"].get(category.partition("_")[2], []):
        value = inputs.get(measurement)
        text = "" if value is None else str(value).strip()
        if text and not is_positive_measurement(text):
            label = labels.get(measurement, measurement)
            found.append({"field": f"{INPUTS_PATH}.{measurement}", "label": label,
                          "message": f"Depop {label}: “{text}” is not a measurement. "
                                     "Enter a positive length in inches or cm, or clear it."})
    return found


def depop_measurements_from_notes(notes: dict | None, listing: dict | None = None) -> dict[str, Any]:
    """Depop's measurements block, in inches, from Item Details."""
    parsed = notes if isinstance(notes, dict) else {}
    values = stored_measurements(parsed)[active_garment(listing, parsed)]
    rows = []
    for field in DEPOP_MEASUREMENT_FIELDS:
        amount = next((values.get(key) for key in field["keys"] if values.get(key)), "")
        if not amount:
            continue
        rows.append({
            "id": field["id"],
            "label": field["labels"][0],
            "value": amount,
            "unit": "in",
        })
    return {"unit": "in", "values": rows}


def measurement_inputs(specifics: dict) -> dict:
    stored = specifics.get("measurements")
    block = stored if isinstance(stored, dict) else {}
    aliases = {"pit_to_pit": "pit-to-pit", "sleeve": "sleeve-length", "leg_opening": "leg-opening", "hip": "hips"}
    result = {}
    rows = block.get("values")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("id") or row.get("value") is None:
            continue
        value = str(row["value"]).strip()
        if not value:
            continue
        if not re.search(r'(?:cm|inches|inch|in\.?|["″])$', value, re.I):
            value = f"{value} {row.get('unit') or block.get('unit') or 'in'}"
        result[aliases.get(row["id"], row["id"])] = value
    overrides = specifics.get("measurementInputs")
    if isinstance(overrides, dict):
        result.update(overrides)
    return result


def sync_depop_measurements(
    listing: dict,
    notes: dict | None,
    *,
    force: bool = False,
    clear_empty: bool = False,
) -> bool:
    """Copy stored inches onto the Depop block unless the seller locked it."""
    from anteroom.services.seller_overrides import is_locked

    if not isinstance(listing, dict):
        return False
    if not force and is_locked(listing, _PATH):
        return False
    built = depop_measurements_from_notes(notes, listing)
    if not built["values"] and not force and not clear_empty:
        return False
    depop = listing.get("depop_specifics")
    if not isinstance(depop, dict):
        depop = {}
    if built["values"]:
        if depop.get("measurements") == built:
            return False
        depop = dict(depop)
        depop["measurements"] = built
    else:
        if "measurements" not in depop:
            return False
        depop = dict(depop)
        depop.pop("measurements", None)
    listing["depop_specifics"] = depop
    return True
