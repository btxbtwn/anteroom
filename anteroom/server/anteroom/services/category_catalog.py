"""Observed category trees and reusable field definitions, without listing values."""
import json

from sqlalchemy.orm import Session

from anteroom.models.catalog import CategorySchema


def _schema_rows_by_marketplace(db: Session, general_path: str) -> dict[str, CategorySchema]:
    path = str(general_path or "").strip()
    if not path:
        return {}
    return {
        str(row.marketplace or "").strip().lower(): row
        for row in db.query(CategorySchema).filter_by(general_path=path).all()
    }


def schema_context(db: Session, path: str) -> str:
    rows = list(_schema_rows_by_marketplace(db, path).values())
    if not rows and path:
        try:
            from anteroom.services.catalog_index import search_catalog
            hits = search_catalog(db, path, kind="schema", top_k=6)
            seen = set()
            matched = []
            for hit in hits:
                key = (hit.get("marketplace"), hit.get("general_path") or hit.get("path"))
                if key in seen:
                    continue
                seen.add(key)
                row = db.query(CategorySchema).filter_by(
                    general_path=str(hit.get("general_path") or ""),
                    marketplace=str(hit.get("marketplace") or ""),
                ).first()
                if row:
                    matched.append(row)
            rows = matched
        except Exception:
            rows = []
    if not rows:
        return ""
    return "\n\n--- Observed category fields ---\n" + json.dumps({row.marketplace: {
        "category_path": row.category_path, "fields": row.fields,
    } for row in rows}, ensure_ascii=False) + (
        "\nResolve every applicable field using photo evidence and initial seller notes. "
        "Use exact allowed option labels. Infer supportable facts; leave unsupported facts empty and note them — never ask. "
        "Fill every applicable field in the listing JSON now (root fields or marketplace *_specifics). "
        "These are observed fields, not proof that all conditional fields have been exposed.\n"
    )
