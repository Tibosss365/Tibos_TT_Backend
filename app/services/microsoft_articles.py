"""Adds the official Microsoft help links to the Knowledge Base."""
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.data.microsoft_articles import MICROSOFT_ARTICLES
from app.models.knowledge import KBArticle, KBArticleTranslation


async def add_missing(db: AsyncSession, author_id: UUID) -> int:
    """Create the ones that are not there yet. Existing articles, including any
    an admin has edited or unpublished, are left alone."""
    have = set((await db.execute(select(KBArticle.slug).where(KBArticle.slug.like("ms-%")))).scalars().all())
    added = 0
    for slug, audience, title, summary, url in MICROSOFT_ARTICLES:
        if f"ms-{slug}" in have:
            continue
        db.add(KBArticle(
            slug=f"ms-{slug}", status="published", author_id=author_id, reference_url=url,
            visibility="public" if audience == "customer" else "internal",
            published_at=datetime.now(timezone.utc),
            translations=[KBArticleTranslation(language="en", title=title, content=summary, excerpt=summary)],
        ))
        added += 1
    await db.flush()
    return added
