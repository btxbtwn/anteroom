"""Current editor definitions for chat, including empty and optional fields."""
from __future__ import annotations

import copy
import json
import re
from functools import lru_cache

from sqlalchemy.orm import Session

from anteroom.config import skills_dir
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import native_contract, native_field_fill
from anteroom.services.general_measurements import measurement_form_fields
from anteroom.services.marketplaces import get_selected_marketplaces
from anteroom.services.seller_overrides import get_path


def _latest_listing_and_notes(db: Session, conv_id: str) -> tuple[dict | None, str | None]:
    revisions = ListingRepo(db).get_revisions(conv_id)
    if not revisions or not isinstance(revisions[0].listing_json, dict):
        return None, None
    conv = ConversationRepo(db).get(conv_id)
    return copy.deepcopy(revisions[0].listing_json), (conv.notes if conv else None)


@lru_cache(maxsize=1)
def _editor_definitions() -> dict:
    """Parsed listing-editor-fields.json, reused for every prompt."""
    return json.loads((skills_dir() / "list-this/references/listing-editor-fields.json").read_text())


async def forms_prompt(conv_id: str, option_catalog=None) -> str:
    from anteroom.database import in_worker_session

    listing, notes = await in_worker_session(_latest_listing_and_notes, conv_id)
    if listing is None:
        return ""
    definitions = _editor_definitions()
    markets = set(get_selected_marketplaces()) | set(listing.get(native_contract.KEY) or {})
    native = await native_field_fill.load_forms(conv_id, markets, include_depop_category_picker=True)
    forms: dict[str, dict] = {
        "general": {
            "fields": _values(definitions["general"], listing, "general")
            + measurement_form_fields(listing, notes),
        },
    }
    for market in sorted(markets):
        if market in native_field_fill.MARKETS:
            form = native.get(market)
            forms[market] = ({"fields": [
                {key: copy.deepcopy(value) for key, value in row.items()
                 if key in (*native_contract._SCHEMA_KEYS, "value")}
                for row in form.get("fields") or []
            ]} if form and form.get("fields") else {"unavailable": True})
            continue
        fields = copy.deepcopy(definitions["shared"])
        if market == "etsy":
            fields += copy.deepcopy(definitions["package"] + definitions["etsy"])
            fields += [{**row, "key": f"etsy_specifics.category_specifics.{row['key']}"}
                       for row in definitions["etsy_optionals"]]
        fields += await _category_fields(listing, market)
        # Preserve access to existing free-text specifics as the editor does.
        specifics = listing.get(f"{market}_specifics") or {}
        if isinstance(specifics, dict):
            fields += [{"key": f"{market}_specifics.{key}", "label": key}
                       for key, value in specifics.items() if not isinstance(value, dict)
                       and key.casefold() not in {"categoryid", "category"}
                       and f"{market}_specifics.{key}" not in {row["key"] for row in fields}]
        for row in fields:
            key = row["key"]
            if key == "price":
                row["key"] = definitions["marketplace_price_keys"].get(market, key)
            elif "." not in key and key in definitions["followed_general"]:
                row["key"] = f"{market}_specifics.{key}"
        unique = {row["key"]: row for row in fields}
        forms[market] = {"fields": _values(list(unique.values()), listing, market)}
    from anteroom.services.option_lookup import project_row

    if option_catalog is not None:
        option_catalog.add_forms(forms)
    forms = {market: {**form, "fields": [project_row(row) for row in form.get("fields") or []]}
             for market, form in forms.items()}
    return (
        "\n\n--- Current editable forms ---\n"
        "These current editor forms override historical, reference and saved native form instructions above. "
        "Every row is accessible, including optional and empty fields. Use fields rows with path and value "
        "to save changes. Copy an exact choice; where option_values maps labels to IDs, save its ID. "
        "For a selection-only row with options_lookup, search for the intended choice and save its returned value. "
        "Respect locked fields, types, limits and dependent choices. Category changes are allowed when requested; "
        "change the category first and reload its form before choosing dependent values. "
        "Unavailable forms or choices require a connection or reload; never invent their fields or IDs, "
        "and do not substitute historical or reference options for an unavailable live picker. "
        "Preserve unrelated fields and seller decisions. Options are not evidence of product facts. "
        "Saving updates Anteroom only. Never publish or send to marketplaces.\n"
        + json.dumps(forms, ensure_ascii=False)
    )


def _values(fields: list[dict], listing: dict, market: str) -> list[dict]:
    from anteroom.models.listing_values import marketplace_dropdown_forms

    static = marketplace_dropdown_forms().get("vendoo" if market == "general" else market) or {}

    def fold(text: str) -> str:
        return re.sub(r"[^a-z0-9]", "", text.casefold())

    choices = {fold(key): values for key, values in static.items()}
    aliases = {"size": "ussize", "primarycolor": "primarycolor", "secondarycolor": "secondarycolor"}
    result = []
    for field in fields:
        row = {**field, "path": field["key"], "value": get_path(listing, field["key"])}
        if row["value"] is None and field["key"].startswith(f"{market}_specifics."):
            leaf = field["key"].removeprefix(f"{market}_specifics.")
            if leaf in {"title", "description", "brand", "size", "department", "price"}:
                row["value"] = listing.get(leaf)
        key = fold(field["key"].split(".")[-1])
        options = choices.get(aliases.get(key, key) if market == "general" else key)
        if options and not row.get("options"):
            row.update(options=options, options_source="reference")
        result.append(row)
    return result


async def _category_fields(listing: dict, market: str) -> list[dict]:
    from anteroom.models.listing_values import marketplace_dropdown_forms
    from anteroom.services.category_fields import listing_category_ids
    from anteroom.services.form_schema import field_applies, labels_for_spec
    from anteroom.services.leaf_schemas import leaf_specifics

    static = marketplace_dropdown_forms().get(market) or {}
    category = listing_category_ids(listing).get(market)
    specs = await leaf_specifics(market, category) if category else {}
    fields = []
    for spec in (specs or {}).values():
        if field_applies(spec.display, listing):
            fields.append({"key": f"{market}_specifics.{spec.key}", "label": spec.display,
                           "required": spec.required, "multi": spec.multi,
                           "selection_only": spec.selection_only,
                           "options": labels_for_spec(spec, listing) or static.get(spec.key, [])})
    known = {row["key"] for row in fields}
    fields += [{"key": f"{market}_specifics.{key}", "label": key, "options": options,
                "options_source": "reference"}
               for key, options in static.items() if f"{market}_specifics.{key}" not in known]
    if market == "etsy":
        from anteroom.services.direct_categories import overlay_live_fields

        raw = [{**row, "key": row["key"].removeprefix("etsy_specifics.")} for row in fields]
        fields = [{**row, "key": f"etsy_specifics.{row['key']}"}
                  for row in await overlay_live_fields(listing, market, raw)]
    return fields


