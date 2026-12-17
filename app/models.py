from datetime import datetime, date
from sqlalchemy import Boolean, ForeignKey, String, Text, Integer, DateTime, Date, UniqueConstraint, JSON, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class User(Base):
    """The Spark account. Single-user for now, but kept as a table so more accounts are additive later."""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Library(Base):
    """A user-created collection. `game` selects the game module that drives its schema/UI."""
    __tablename__ = "libraries"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    game: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    dashboard_layout: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # View-only visibility for signed-out guests. Off by default.
    guest_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))

    entries: Mapped[list["Entry"]] = relationship(back_populates="library", cascade="all, delete-orphan")


class CatalogCard(Base):
    """Every card that exists in a game. Shared by all libraries of that game."""
    __tablename__ = "catalog_cards"
    __table_args__ = (UniqueConstraint("game", "source_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    game: Mapped[str] = mapped_column(String(40), index=True)
    source_id: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200), index=True)
    set_id: Mapped[str | None] = mapped_column(String(40), index=True)
    set_name: Mapped[str | None] = mapped_column(String(120))
    number: Mapped[str | None] = mapped_column(String(20))
    rarity: Mapped[str | None] = mapped_column(String(60))
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # raw source JSON + game-specific fields


class Entry(Base):
    """A card (or stack of identical cards) a library owns."""
    __tablename__ = "entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    catalog_card_id: Mapped[int] = mapped_column(ForeignKey("catalog_cards.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    condition: Mapped[str | None] = mapped_column(String(30))
    finish: Mapped[str | None] = mapped_column(String(40))     # holo, reverse holo, 1st edition...
    language: Mapped[str | None] = mapped_column(String(30))
    location: Mapped[str | None] = mapped_column(String(120))  # binder / box
    acquired_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    extra: Mapped[dict | None] = mapped_column(JSON)          # game-specific entry fields

    library: Mapped[Library] = relationship(back_populates="entries")
    card: Mapped[CatalogCard] = relationship()
