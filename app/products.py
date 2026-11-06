"""
Collab suite product catalog.

- default=True  → every user gets access automatically (signup + backfill on session).
- default=False → invite / admin only; not granted to all users.

Add new suite tools here. Users already in the system pick up new *default*
products the next time their profile is loaded (login, /auth/me, token refresh).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models import ProductAccess, User


@dataclass(frozen=True)
class ProductDef:
    slug: str
    name: str
    description: str = ""
    default: bool = True  # if True, auto-grant to all users
    url: str = ""         # public app URL for dashboard links
    icon: str = ""        # simple emoji or short label for UI


# Central registry — edit this list when adding platforms to the suite.
PRODUCTS: tuple[ProductDef, ...] = (
    ProductDef(
        slug="editor",
        name="Editor",
        description="Collaborative document editor",
        default=True,
        url="https://editor.collab.name.ng",
        icon="📝",
    ),
    ProductDef(
        slug="project",
        name="Project",
        description="Research and project workspace",
        default=True,
        url="https://project.collab.name.ng",
        icon="📁",
    ),
    ProductDef(
        slug="decks",
        name="Decks",
        description="Collaborative decks and presentations",
        default=True,
        url="https://decks.collab.name.ng",
        icon="📊",
    ),
    ProductDef(
        slug="venue",
        name="Venue",
        description="Live meeting rooms and venues",
        default=True,
        url="https://venue.collab.name.ng",
        icon="🏛️",
    ),
    ProductDef(
        slug="crede",
        name="Crede",
        description="Verified professional identity & smart CV generation",
        default=True,
        url="https://crede.collab.name.ng",
        icon="🪪",
    ),
    # Example non-default (not granted to everyone):
    # ProductDef(slug="labs", name="Labs", description="Experimental features", default=False),
)


def all_slugs() -> list[str]:
    return [p.slug for p in PRODUCTS]


def default_slugs() -> list[str]:
    return [p.slug for p in PRODUCTS if p.default]


def optional_slugs() -> list[str]:
    return [p.slug for p in PRODUCTS if not p.default]


def get_product(slug: str) -> ProductDef | None:
    slug = (slug or "").strip().lower()
    for p in PRODUCTS:
        if p.slug == slug:
            return p
    return None


def is_known_product(slug: str) -> bool:
    return get_product(slug) is not None


def ensure_default_products(db: Session, user: User) -> list[str]:
    """
    Grant every *default* suite product the user is missing.
    Safe to call on every login /me — only inserts missing rows.
    Returns the full list of product slugs the user can access after backfill.
    """
    existing = {p.product for p in user.product_access}
    added = False
    for slug in default_slugs():
        if slug not in existing:
            db.add(ProductAccess(user_id=user.id, product=slug, role="member"))
            existing.add(slug)
            added = True
    if added:
        db.commit()
        db.refresh(user)
        # Reload relationship so callers see fresh rows
        db.expire(user, ["product_access"])
        _ = user.product_access
    return sorted(existing)


def grant_product_access(
    db: Session,
    user: User,
    product: str,
    role: str = "member",
) -> ProductAccess:
    """Grant (or update role for) a product — used for optional / invite-only apps."""
    product = product.strip().lower()
    row = (
        db.query(ProductAccess)
        .filter(ProductAccess.user_id == user.id, ProductAccess.product == product)
        .first()
    )
    if row:
        row.role = role
    else:
        row = ProductAccess(user_id=user.id, product=product, role=role)
        db.add(row)
    db.commit()
    db.refresh(user)
    return row


def catalog_public() -> list[dict]:
    """Public catalog for UIs (what exists + which are default)."""
    return [
        {
            "slug": p.slug,
            "name": p.name,
            "description": p.description,
            "default": p.default,
            "url": p.url,
            "icon": p.icon,
        }
        for p in PRODUCTS
    ]
