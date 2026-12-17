"""Knowledge articles that fit a ticket, for the technician working on it."""
import re
from uuid import UUID

from sqlalchemy import Integer, Text, cast, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KBArticle, KBArticleTranslation, KBTicketArticleLink
from app.models.ticket import Ticket
from app.models.user import UserRole

# Words found in nearly every ticket subject; on their own they say nothing.
_GENERIC = frozenset(
    "unable issue issues problem error errors working work not cannot can user users request "
    "help need please new the and for with from after when not able getting since today yesterday morning microsoft office365 365 set app".split()
)
# Also an everyday word ("office printer"): counts only together with a second word.
_WEAK = frozenset({"office", "receive", "received", "receiving"})
# "1. do this", "2) do that", "- another", "• and so on"
_STEP = re.compile(r"^\s*(?:\d{1,2}[.)]|[-*•])\s+(.+?)\s*$", re.MULTILINE)
_HIDDEN_FROM_CUSTOMERS = ("internal", "agent_only")


def steps_in(content: str) -> list[str]:
    """The numbered or bulleted lines of an article (plain text)."""
    return [s[:300] for s in _STEP.findall(content or "")][:20]


def visibilities_for(role: UserRole) -> list[str]:
    # "customer_specific" articles are never suggested: they belong to one customer only.
    return ["public", *_HIDDEN_FROM_CUSTOMERS] if role != UserRole.user else ["public"]


def _summary(article_id, slug, visibility, url, title, excerpt, content) -> dict:
    text = " ".join((excerpt or content or "").split())
    return {
        "id": str(article_id),
        "slug": slug,
        "title": title,
        "url": url,          # an outside help page (e.g. Microsoft's), if the article is one
        "excerpt": text[:150] + ("…" if len(text) > 150 else ""),
        "internal": visibility in _HIDDEN_FROM_CUSTOMERS,
        "steps": steps_in(content),
    }


async def suggest(db: AsyncSession, subject: str, role: UserRole, ticket_id: UUID | None = None,
                  limit: int = 4) -> list[dict]:
    """Articles someone linked to the ticket first, then those that match the subject."""
    columns = (
        KBArticle.id, KBArticle.slug, KBArticle.visibility, KBArticle.reference_url,
        KBArticleTranslation.title, KBArticleTranslation.excerpt, KBArticleTranslation.content,
    )
    usable = (
        KBArticle.status == "published",
        KBArticle.visibility.in_(visibilities_for(role)),
        KBArticleTranslation.language == "en",
    )
    base = select(*columns).join(KBArticleTranslation, KBArticleTranslation.article_id == KBArticle.id).where(*usable)

    rows = []
    if ticket_id:
        rows = list((await db.execute(
            base.join(KBTicketArticleLink, KBTicketArticleLink.article_id == KBArticle.id)
            .where(KBTicketArticleLink.ticket_id == ticket_id)
        )).all())
    subject = re.sub(r"(?i)\bout[ -]of[ -]office\b", "automatic reply", subject or "")
    words = [w for w in re.findall(r"[A-Za-z0-9]{3,}", subject) if w.lower() not in _GENERIC]
    if words and len(rows) < limit:
        # Any of the words may match (the article search box needs all of them,
        # which a whole ticket subject almost never does). Title hits rank highest.
        query = cast(
            func.replace(cast(func.plainto_tsquery("english", " ".join(words)), Text), "&", "|"), TSQUERY,
        )
        document = func.setweight(func.to_tsvector("english", KBArticleTranslation.title), literal_column("'A'")).op("||")(
            func.setweight(func.to_tsvector("english", func.coalesce(KBArticleTranslation.content, "")), literal_column("'D'"))
        )
        # One stray word in the text is not enough: the title must match, or two words must.
        strong = " ".join(w for w in words if w.lower() not in _WEAK)
        title_hit = func.to_tsvector("english", KBArticleTranslation.title).op("@@")(
            cast(func.replace(cast(func.plainto_tsquery("english", strong), Text), "&", "|"), TSQUERY)
        )
        words_hit = sum(
            cast(document.op("@@")(func.plainto_tsquery("english", w)), Integer)
            for w in {w.lower() for w in words[:12]}
        )
        found = (await db.execute(
            base.where(document.op("@@")(query), or_(title_hit, words_hit >= 2))
            .order_by(func.ts_rank(document, query).desc(), KBArticle.view_count.desc())
            .limit(limit + len(rows))
        )).all()
        seen: set[UUID] = {r.id for r in rows}
        rows += [r for r in found if r.id not in seen]

    return [_summary(*row) for row in rows[:limit]]
