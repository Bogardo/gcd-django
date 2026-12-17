# SPDX-FileCopyrightText: Grand Comics Database contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Performance tests for issue endpoints."""

from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.gcd.models import Brand, Cover, Story, StoryType


def _create_issue(
    series,
    *,
    number,
    sort_code,
    variant_of=None,
    variant_cover_status=3,
):
    """Create a minimal issue row for performance tests."""
    return series.issue_set.model.objects.create(
        number=number,
        title='',
        volume='',
        isbn='',
        valid_isbn='',
        variant_name='',
        barcode='',
        publication_date='',
        key_date='2024-01-01',
        on_sale_date='2024-01-08',
        sort_code=sort_code,
        indicia_frequency='',
        price='',
        editing='Editor One; Editor Two',
        notes='',
        indicia_printer_sourced_by='',
        series=series,
        variant_of=variant_of,
        variant_cover_status=variant_cover_status,
    )


def test_issue_list_query_count(api_client, series):
    """The issue list stays on the expected query budget."""
    brand = Brand.objects.create(
        name='Test Brand',
        year_began=1960,
        notes='',
    )
    series.is_comics_publication = True
    series.save()
    first = _create_issue(series, number='1', sort_code=1)
    second = _create_issue(series, number='2', sort_code=2)
    first.brand_emblem.add(brand)
    second.brand_emblem.add(brand)
    first.keywords.add('alpha')
    second.keywords.add('beta')
    Cover.objects.create(issue=first)
    Cover.objects.create(issue=second)

    with CaptureQueriesContext(connection) as context:
        response = api_client.get(reverse('api-v2-issue-list'))

    assert response.status_code == 200
    assert len(context) == 8


def test_issue_detail_query_count(api_client, issue):
    """The issue detail endpoint avoids lazy-loading regressions."""
    story_type, _ = StoryType.objects.get_or_create(
        name='Comic Story',
        defaults={'sort_code': 19},
    )
    issue.series.is_comics_publication = True
    issue.series.save()
    issue.keywords.add('detail')
    Cover.objects.create(issue=issue)
    story = Story.objects.create(
        title='Lead Story',
        feature='Feature Text',
        sequence_number=1,
        page_count=Decimal('10.000'),
        script='Writer One; Writer Two',
        pencils='Penciler One',
        inks='Inker One',
        colors='Colorist One',
        letters='Letterer One',
        editing='Story Editor',
        job_number='JOB-1',
        genre='superhero',
        characters='Batman',
        synopsis='Story synopsis',
        reprint_notes='',
        notes='Story notes',
        issue=issue,
        type=story_type,
    )
    story.keywords.add('story-alpha')

    with CaptureQueriesContext(connection) as context:
        response = api_client.get(
            reverse('api-v2-issue-detail', kwargs={'pk': issue.pk}),
        )

    assert response.status_code == 200
    assert len(context) == 10


def test_issue_list_variant_cover_query_count(api_client, series):
    """Variant cover fallback avoids per-row cover lookups."""
    series.is_comics_publication = True
    series.save()
    base = _create_issue(series, number='1', sort_code=1)
    first_variant = _create_issue(
        series,
        number='1/A',
        sort_code=2,
        variant_of=base,
        variant_cover_status=1,
    )
    second_variant = _create_issue(
        series,
        number='1/B',
        sort_code=3,
        variant_of=base,
        variant_cover_status=1,
    )
    Cover.objects.create(issue=base)

    with CaptureQueriesContext(connection) as context:
        response = api_client.get(reverse('api-v2-issue-list'))

    assert response.status_code == 200
    assert response.data['count'] == 3
    assert response.data['results'][1]['id'] == first_variant.pk
    assert response.data['results'][2]['id'] == second_variant.pk
    # Count the two standalone prefetches, excluding timestamp subqueries.
    cover_queries = [
        query['sql']
        for query in context.captured_queries
        if query['sql'].startswith('SELECT `gcd_cover`.`id`')
    ]
    assert len(cover_queries) == 2


@pytest.mark.parametrize('page', [1, 2])
def test_issue_sync_query_count(api_client, series, page):
    """A delta page includes the cutoff in the page query."""
    for n in range(1, 6):
        _create_issue(series, number=str(n), sort_code=n)
    params = {
        'modified__gte': '2000-01-01T00:00:00Z',
        'page_size': 2,
        'page': page,
    }
    url = reverse('api-v2-issue-list')
    with CaptureQueriesContext(connection) as context:
        response = api_client.get(url, params)
    assert response.status_code == 200
    assert response.data['next']
    assert len(context) == 7

    with CaptureQueriesContext(connection) as context:
        cached = api_client.get(
            url, params, HTTP_IF_NONE_MATCH=response['ETag']
        )
    assert cached.status_code == 304
    assert len(context) == 1
