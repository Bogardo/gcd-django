# SPDX-FileCopyrightText: Grand Comics Database contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Modification times of issue representations in API v2."""

from datetime import UTC, datetime

from django.db.models import Case, Exists, F, OuterRef, Q, Subquery, When
from django.db.models.functions import Coalesce, Greatest

from apps.gcd.models import Cover, Issue
from apps.gcd.models.issue import VCS_Codes


def _uses_base_cover():
    """Match the fallback in the issue serializer's _cover_url."""
    active = Cover.objects.filter(issue_id=OuterRef('pk'), deleted=False)
    return Q(
        variant_of_id__isnull=False,
        variant_cover_status=VCS_Codes.NO_DIFFERENCE,
    ) & ~Exists(active)


def issue_modified():
    """Include deleted scans so removing a cover advances the timestamp."""

    def latest_cover(field):
        return Subquery(
            Cover.objects.filter(issue_id=OuterRef(field))
            .order_by('-modified')
            .values('modified')[:1]
        )

    inherited = Case(
        When(_uses_base_cover(), then=latest_cover('variant_of_id'))
    )
    return Greatest(
        'modified',
        Coalesce(latest_cover('pk'), 'modified'),
        Coalesce(inherited, 'modified'),
    )


def materialized_ids(ids):
    """Wrap an ID query for use in an IN predicate on MySQL.

    MySQL rejects LIMIT inside IN and may run a correlated UNION for
    every issue. Selecting from a derived table avoids both problems.
    """
    return Subquery(ids, template='(SELECT * FROM (%(subquery)s) changes)')


def upper_bounds(bounds):
    """Return only the upper bounds on a modification time."""
    return {
        k: v
        for k, v in bounds.items()
        if k in ('modified__lt', 'modified__lte')
    }


def _visible_issues(variant):
    issues = Issue.objects.filter(deleted=False)
    if variant is not None:
        issues = issues.filter(variant_of__isnull=not variant)
    return issues


def latest_issue_change(bounds, variant=None):
    """Use each time index backwards, including only eligible sources.

    A row beyond the upper bound disqualifies the entire issue, including
    older covers. A lower bound cannot change a nonempty result's maximum.
    """
    upper = upper_bounds(bounds)
    issues = _visible_issues(variant)
    if upper:
        issues = issues.alias(api_modified=issue_modified()).filter(
            **{'api_' + k: v for k, v in upper.items()}
        )
    direct = issues.filter(pk=OuterRef('issue_id'))
    inherited = issues.filter(
        _uses_base_cover(), variant_of_id=OuterRef('issue_id')
    )
    covers = Cover.objects.filter(Exists(direct) | Exists(inherited), **upper)

    def newest(qs):
        return qs.order_by('-modified').values_list('modified', flat=True)[:1]

    times = newest(issues.filter(**upper)).union(newest(covers), all=True)
    latest = times.order_by('-modified').first()
    if latest is None:
        return None
    if 'modified__gt' in bounds and latest <= bounds['modified__gt']:
        return None
    if 'modified__gte' in bounds and latest < bounds['modified__gte']:
        return None
    return latest


def _issue_edits(bounds, variant):
    """Use the issue time index only for issues not superseded by a cover."""
    newer = Cover.objects.filter(modified__gt=OuterRef('modified'))
    issues = _visible_issues(variant).filter(**bounds)
    return (
        issues.exclude(Exists(newer.filter(issue_id=OuterRef('pk'))))
        .exclude(
            _uses_base_cover(),
            Exists(newer.filter(issue_id=OuterRef('variant_of_id'))),
        )
        .order_by('modified', 'id')
    )


def changed_issue_ids(*, limit=None, variant=None, **bounds):
    """Merge a page of issue edits with covers that might precede its end."""
    covers = Cover.objects.filter(**bounds)
    if limit is None:
        issues = Issue.objects.filter(deleted=False, **bounds).order_by()
    else:
        issues = _issue_edits(bounds, variant)[:limit]
        # Each edit here is a guaranteed match. Cover-only changes can
        # only move the end of the page earlier. Include ties and keep
        # the full cover interval when there are fewer edits than needed.
        # Keep this in the same SQL statement to avoid a stale cutoff.
        cutoff = issues.values('modified')[limit - 1 : limit]
        until = Coalesce(Subquery(cutoff), datetime.max.replace(tzinfo=UTC))
        # No cover at or before the oldest visible issue can advance it.
        first = (
            Issue.objects.filter(deleted=False)
            .order_by('modified')
            .values('modified')[:1]
        )
        covers = covers.filter(
            modified__gt=Subquery(first), modified__lte=until
        )
    # Look up variants by base ID. Checking status in the projection keeps
    # MySQL from reading all variants with this status for a small interval.
    # NULL never matches the outer issue ID.
    variants = Issue.objects.filter(
        variant_of_id__in=covers.order_by().values('issue_id')
    ).annotate(candidate=Case(When(_uses_base_cover(), then='pk')))
    covers = covers.filter(modified__gt=F('issue__modified'))
    ids = issues.values('pk').union(
        covers.order_by().values('issue_id'),
        variants.order_by().values('candidate'),
        all=True,
    )
    return materialized_ids(ids)
