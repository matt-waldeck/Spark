"""Set progress for the Sets tab.

Secret rares: cards numbered past the set's printed total (e.g. 190/189), plus lettered extras such as TG05 in a
numbered set. Master set: every finish of every card counts separately. Cards whose details aren't downloaded yet
have unknown finishes and count once."""
import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .games import GameModule
from .models import CatalogCard, Entry

NOT_A_FINISH = {"wPromo"}   # a stamped promo, not part of a master set


def natural(number: str | None) -> list:
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"(\d+)", number or "") if p]


@dataclass
class Slot:
    """One card of a set, and what this library has of it."""
    card: object            # row with id, source_id, name, number
    secret: bool
    finishes: list[str]     # what a master set needs; [""] when unknown
    have: set[str]          # which of those are owned
    qty: int                # copies owned, any finish


def load_sets(db: Session, game: GameModule, library_id: int, set_id: str | None = None) -> list[dict]:
    """Every set in the catalog (or one), each with its slots in card-number order."""
    stmt = select(CatalogCard.id, CatalogCard.source_id, CatalogCard.name, CatalogCard.number, CatalogCard.set_id,
                  CatalogCard.set_name, CatalogCard.data["series"].as_string().label("series"),
                  CatalogCard.data["set_release_date"].as_string().label("released"),
                  CatalogCard.data["set_logo"].as_string().label("logo"),
                  CatalogCard.data["set_total_official"].as_integer().label("official"),
                  CatalogCard.data["variants"].label("variants")) \
        .where(CatalogCard.game == game.key, CatalogCard.set_id.is_not(None))
    if set_id:
        stmt = stmt.where(CatalogCard.set_id == set_id)
    owned: dict[int, list] = {}
    for card_id, finish, qty in db.execute(select(Entry.catalog_card_id, Entry.finish, func.sum(Entry.quantity))
                                           .where(Entry.library_id == library_id)
                                           .group_by(Entry.catalog_card_id, Entry.finish)):
        owned.setdefault(card_id, []).append((finish, qty))

    grouped: dict[str, list] = {}
    for row in db.execute(stmt):
        grouped.setdefault(row.set_id, []).append(row)

    out = []
    for sid, rows in grouped.items():
        def first(key):
            return max((getattr(r, key) for r in rows if getattr(r, key) is not None), default=None)
        official = first("official")
        numbered = any((r.number or "").isdigit() for r in rows)   # all-lettered promo sets have no secrets
        slots = []
        for r in sorted(rows, key=lambda r: natural(r.number)):
            number = r.number or ""
            secret = bool(official and numbered and (int(number) > official if number.isdigit() else number))
            keys = [k for k in game.variant_labels if k in (r.variants or []) and k not in NOT_A_FINISH]
            finishes = [game.variant_labels[k] for k in keys] or [""]
            mine = owned.get(r.id, [])
            have = {f for f, _ in mine if f in finishes}
            if mine and not have:                 # owned, but no recognised finish recorded
                have = {finishes[0]}
            slots.append(Slot(r, secret, finishes, have, sum(q for _, q in mine)))
        out.append({"id": sid, "name": first("set_name") or sid, "series": first("series") or "Other",
                    "released": first("released"), "logo": first("logo"), "slots": slots})
    return out


def progress(s: dict, master: bool, secret: str | None) -> dict:
    """Apply the toggles. secret: "1" on, "0" off, None = on only if a secret rare from this set is owned."""
    include = secret == "1" or (secret != "0" and any(x.secret and x.qty for x in s["slots"]))
    slots = [x for x in s["slots"] if include or not x.secret]
    if master:
        total, have = sum(len(x.finishes) for x in slots), sum(len(x.have) for x in slots)
    else:
        total, have = len(slots), sum(1 for x in slots if x.qty)
    return {**s, "slots": slots, "total": total, "owned": have, "secret_on": include,
            "has_secrets": any(x.secret for x in s["slots"])}
