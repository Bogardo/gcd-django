# SPDX-FileCopyrightText: Grand Comics Database contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Modification times for issues whose covers change independently."""

from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils.http import http_date

from apps.gcd.models import Cover, Issue
from apps.gcd.models.issue import VCS_Codes

EARLY = datetime(2024, 1, 1, tzinfo=UTC)
MIDDLE = EARLY + timedelta(days=1)
LATE = EARLY + timedelta(days=2)


def _set_modified(obj, when):
    """Set a deterministic timestamp without triggering auto_now."""
    type(obj).objects.filter(pk=obj.pk).update(modified=when)


def _cover(issue, when):
    cover = Cover.objects.create(issue=issue)
    _set_modified(cover, when)
    return cover


def _detail(issue):
    return reverse('api-v2-issue-detail', kwargs={'pk': issue.pk})


@pytest.mark.parametrize(
    'cover_times, expected',
    [
        ([], MIDDLE),
        ([EARLY], MIDDLE),
        ([LATE], LATE),
        ([EARLY, LATE], LATE),
        ([LATE, EARLY], LATE),
    ],
)
def test_issue_modified_uses_latest_change(
    api_client, issue, cover_times, expected
):
    """List and detail expose the latest timestamp in JSON and HTTP."""
    _set_modified(issue, MIDDLE)
    for when in cover_times:
        _cover(issue, when)

    detail = api_client.get(_detail(issue))
    listing = api_client.get(reverse('api-v2-issue-list'))
    for response, row in [
        (detail, detail.data),
        (listing, listing.data['results'][0]),
    ]:
        assert datetime.fromisoformat(row['modified']) == expected
        assert response['Last-Modified'] == http_date(expected.timestamp())
    issue.refresh_from_db()
    assert issue.modified == MIDDLE


@pytest.mark.parametrize('action', ['add', 'replace', 'delete'])
@pytest.mark.parametrize('endpoint', ['list', 'detail'])
def test_cover_change_invalidates_cached_issue(
    api_client, issue, endpoint, action
):
    """Both conditional headers detect changes, even with the same URL."""
    _set_modified(issue, EARLY)
    if action != 'add':
        cover = _cover(issue, MIDDLE)
    url = (
        reverse('api-v2-issue-list') if endpoint == 'list' else _detail(issue)
    )
    original = api_client.get(url)

    def revalidate(response, status):
        by_etag = api_client.get(url, HTTP_IF_NONE_MATCH=response['ETag'])
        by_date = api_client.get(
            url, HTTP_IF_MODIFIED_SINCE=response['Last-Modified']
        )
        assert (by_etag.status_code, by_date.status_code) == (status, status)

    revalidate(original, 304)
    if action == 'add':
        _cover(issue, LATE)
    else:
        if action == 'delete':
            cover.delete()
        _set_modified(cover, LATE)

    revalidate(original, 200)
    fresh = api_client.get(url)
    assert fresh['Last-Modified'] == http_date(LATE.timestamp())
    assert fresh['ETag'] != original['ETag']
    revalidate(fresh, 304)
    row = fresh.data['results'][0] if endpoint == 'list' else fresh.data
    assert datetime.fromisoformat(row['modified']) == LATE
    assert bool(row['cover_url']) == (action != 'delete')
    issue.refresh_from_db()
    assert issue.modified == EARLY


def test_filtered_list_ignores_unrelated_cover_changes(api_client, issue):
    """Only covers of matching, visible issues affect the list validator."""
    _set_modified(issue, EARLY)
    _cover(issue, MIDDLE)
    url = reverse('api-v2-issue-list')
    params = {'number': issue.number}
    original = api_client.get(url, params)
    other = Issue.objects.create(series=issue.series, sort_code=2, number='2')
    hidden = Issue.objects.create(
        series=issue.series, sort_code=3, number=issue.number, deleted=True
    )
    for unrelated in (other, hidden):
        _set_modified(unrelated, EARLY)
        _cover(unrelated, LATE)
    cached = api_client.get(url, params, HTTP_IF_NONE_MATCH=original['ETag'])
    assert cached.status_code == 304
    assert original['Last-Modified'] == http_date(MIDDLE.timestamp())


@pytest.fixture
def delta_issues(issue):
    """Move the first issue past the second into a tie with the third."""
    second = Issue.objects.create(series=issue.series, sort_code=2, number='2')
    third = Issue.objects.create(series=issue.series, sort_code=3, number='3')
    _set_modified(issue, EARLY)
    _set_modified(second, MIDDLE)
    _set_modified(third, LATE)
    _cover(issue, MIDDLE)
    _cover(issue, LATE)
    return issue, second, third


@pytest.mark.parametrize(
    'bounds, expected',
    [
        ({'modified__gte': MIDDLE}, ['2', '1', '3']),
        ({'modified__gt': MIDDLE}, ['1', '3']),
        ({'modified__lt': LATE}, ['2']),
        ({'modified__lte': MIDDLE}, ['2']),
        ({'modified__gte': MIDDLE, 'modified__lt': LATE}, ['2']),
    ],
)
def test_issue_delta_bounds(api_client, delta_issues, bounds, expected):
    """Apply both bounds to the maximum, including tied timestamps."""
    params = {name: value.isoformat() for name, value in bounds.items()}
    response = api_client.get(reverse('api-v2-issue-list'), params)
    assert response.status_code == 200
    assert response.data['count'] is None
    rows = response.data['results']
    assert [row['number'] for row in rows] == expected
    latest = max(datetime.fromisoformat(row['modified']) for row in rows)
    assert response['Last-Modified'] == http_date(latest.timestamp())


@pytest.mark.parametrize('cursor', [False, True])
def test_issue_delta_pages(api_client, delta_issues, cursor):
    """Page by modification time or walk by ID without duplicate issues."""
    first, second, third = delta_issues
    params = {'modified__gte': MIDDLE.isoformat(), 'page_size': 2}
    if cursor:
        params['cursor'] = ''
    response = api_client.get(reverse('api-v2-issue-list'), params)
    expected = [first.pk, second.pk] if cursor else [second.pk, first.pk]
    assert [row['id'] for row in response.data['results']] == expected
    assert response.data['next']
    last = api_client.get(response.data['next'])
    assert [row['id'] for row in last.data['results']] == [third.pk]
    assert last.data['next'] is None


@pytest.mark.parametrize(
    'status, own_cover, expected',
    [
        (VCS_Codes.NO_DIFFERENCE, False, LATE),
        (VCS_Codes.NO_DIFFERENCE, True, MIDDLE),
        (VCS_Codes.ONLY_SCAN_DIFFERENCE, False, EARLY),
    ],
)
def test_variant_follows_base_only_when_using_its_cover(
    api_client, issue, status, own_cover, expected
):
    """A variant with its own scan is independent of the base scan."""
    variant = Issue.objects.create(
        series=issue.series,
        sort_code=2,
        number='1/A',
        variant_of=issue,
        variant_cover_status=status,
    )
    _set_modified(variant, EARLY)
    if own_cover:
        _cover(variant, MIDDLE)
    _cover(issue, LATE)

    detail = api_client.get(_detail(variant))
    assert datetime.fromisoformat(detail.data['modified']) == expected
    assert detail['Last-Modified'] == http_date(expected.timestamp())
    listing = api_client.get(
        reverse('api-v2-issue-list'),
        {'variant_of': 'true', 'modified__gt': MIDDLE.isoformat()},
    )
    ids = [row['id'] for row in listing.data['results']]
    assert ids == ([variant.pk] if expected == LATE else [])


def test_cover_only_sync_revalidates_empty_list(api_client, issue):
    """A first scan alone makes an issue match the inclusive cutoff."""
    _set_modified(issue, EARLY)
    url = reverse('api-v2-issue-list')
    params = {'modified__gte': MIDDLE.isoformat()}
    empty = api_client.get(url, params)
    assert empty.data['results'] == []
    assert 'Last-Modified' not in empty

    cover = _cover(issue, MIDDLE)
    changed = api_client.get(url, params, HTTP_IF_NONE_MATCH=empty['ETag'])
    assert changed.status_code == 200
    assert [row['id'] for row in changed.data['results']] == [issue.pk]
    assert changed['Last-Modified'] == http_date(MIDDLE.timestamp())
    assert (
        api_client.get(
            url, params, HTTP_IF_NONE_MATCH=changed['ETag']
        ).status_code
        == 304
    )

    cover.delete()
    _set_modified(cover, LATE)
    removed = api_client.get(url, {'modified__gte': LATE.isoformat()})
    assert [row['id'] for row in removed.data['results']] == [issue.pk]
    assert removed.data['results'][0]['cover_url'] == ''


def test_sync_cutoff_includes_ties_and_later_pages(api_client, issue):
    """Page past cover-only changes and issues overtaken by a newer scan."""
    _set_modified(issue, EARLY)
    _cover(issue, MIDDLE)
    _cover(issue, MIDDLE)
    for n in range(2, 8):
        other = Issue.objects.create(
            series=issue.series, sort_code=n, number=str(n)
        )
        _set_modified(other, MIDDLE)
        if n == 2:
            _cover(other, LATE)

    url = reverse('api-v2-issue-list')
    params = {'modified__gte': MIDDLE.isoformat(), 'page_size': 2}
    response = api_client.get(url, params)
    for expected in [['1', '3'], ['4', '5'], ['6', '7'], ['2']]:
        assert response.status_code == 200
        assert response['Last-Modified'] == http_date(LATE.timestamp())
        assert [row['number'] for row in response.data['results']] == expected
        if response.data['next']:
            response = api_client.get(response.data['next'])
    assert response.data['next'] is None


def test_filtered_sync_does_not_limit_before_filtering(api_client, issue):
    """A narrow filter may match only issues beyond the first global page."""
    _set_modified(issue, LATE)
    for n in range(2, 5):
        other = Issue.objects.create(
            series=issue.series, sort_code=n, number=str(n)
        )
        _set_modified(other, MIDDLE)
    params = {'modified__gte': MIDDLE.isoformat(), 'page_size': 1}
    url = reverse('api-v2-issue-list')
    response = api_client.get(url, {**params, 'number': issue.number})
    assert [row['id'] for row in response.data['results']] == [issue.pk]
    last = api_client.get(url, {**params, 'page': 'last'})
    assert last.data['results'][0]['id'] == issue.pk
    assert api_client.get(_detail(issue), params).status_code == 200


def test_deep_sync_pages_keep_order_and_bounds(api_client, series):
    """Keep the offset, lookahead and validators on the same filtered set."""
    issues = [
        Issue.objects.create(series=series, sort_code=n, number=str(n))
        for n in range(1, 43)
    ]
    Issue.objects.filter(series=series).update(modified=MIDDLE)
    # The first issue falls outside the range. The second matches twice
    # through covers alone, tied with the remaining issues.
    _cover(issues[0], LATE)
    _set_modified(issues[1], EARLY)
    _cover(issues[1], MIDDLE)
    _cover(issues[1], MIDDLE)
    params = {
        'modified__gte': MIDDLE.isoformat(),
        'modified__lt': LATE.isoformat(),
        'page_size': 2,
        'page': 20,
    }
    url = reverse('api-v2-issue-list')
    response = api_client.get(url, params)
    assert response.status_code == 200
    assert response.data['count'] is None
    assert response['Last-Modified'] == http_date(MIDDLE.timestamp())
    assert [r['number'] for r in response.data['results']] == ['40', '41']

    last = api_client.get(response.data['next'])
    assert [r['number'] for r in last.data['results']] == ['42']
    assert last.data['next'] is None
    previous = api_client.get(last.data['previous'])
    assert previous.data == response.data
    assert api_client.get(url, {**params, 'page': 22}).status_code == 404


def test_second_page_preserves_non_time_filters(api_client, series):
    """Apply the issue number before selecting the page of IDs."""
    for n in range(1, 7):
        row = Issue.objects.create(
            series=series, sort_code=n, number=str(n % 2)
        )
        _set_modified(row, EARLY + timedelta(hours=n))
    url = reverse('api-v2-issue-list')
    params = {
        'modified__gte': EARLY.isoformat(),
        'number': '0',
        'page_size': 2,
    }
    first = api_client.get(url, params)
    last = api_client.get(first.data['next'])
    assert [r['id'] for r in last.data['results']] == [row.pk]
    assert last.data['next'] is None


def test_dense_cursor_uses_public_time(api_client, delta_issues, monkeypatch):
    """A primary-key walk must still include cover-only changes."""
    monkeypatch.setattr('apps.api_v2.filters.issues.CURSOR_EDIT_THRESHOLD', 1)
    first, second, third = delta_issues
    params = {
        'modified__gte': MIDDLE.isoformat(),
        'page_size': 2,
        'cursor': '',
    }
    response = api_client.get(reverse('api-v2-issue-list'), params)
    assert [r['id'] for r in response.data['results']] == [first.pk, second.pk]
    last = api_client.get(response.data['next'])
    assert [r['id'] for r in last.data['results']] == [third.pk]
    assert last.data['next'] is None


@pytest.mark.parametrize('change', ['issue', 'cover'])
def test_last_page_counts_through_the_first_forbidden_offset(
    api_client, series, monkeypatch, change
):
    """The final reachable page can extend past the offset limit."""
    monkeypatch.setattr('apps.api_v2.pagination.MAX_PAGE_OFFSET', 5)
    rows = [
        Issue.objects.create(series=series, sort_code=n, number=str(n))
        for n in range(1, 8)
    ]
    Issue.objects.filter(series=series).update(modified=MIDDLE)
    _set_modified(rows[-1], EARLY)
    url = reverse('api-v2-issue-list')
    params = {
        'modified__gte': MIDDLE.isoformat(),
        'page': 'last',
        'page_size': 3,
    }

    allowed = api_client.get(url, params)
    assert allowed.status_code == 200
    assert allowed.data['count'] == 6
    assert [r['number'] for r in allowed.data['results']] == ['4', '5', '6']

    if change == 'issue':
        _set_modified(rows[-1], LATE)
    else:
        _cover(rows[-1], LATE)
    refused = api_client.get(url, params)
    assert refused.status_code == 400
    assert refused.data['detail'].code == 'page_too_deep'
