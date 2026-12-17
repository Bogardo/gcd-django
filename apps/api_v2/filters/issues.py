# SPDX-FileCopyrightText: Grand Comics Database contributors
# SPDX-License-Identifier: GPL-3.0-only

"""django-filter configuration for v2 issue endpoints."""

from datetime import date

import django_filters
from django.core.exceptions import ValidationError
from django_filters.constants import EMPTY_VALUES

from apps.api_v2.filters.common import (
    TIMESTAMP_FILTER_FIELDS,
    IntegerFilter,
    StrictBooleanFilter,
    TimestampFilterSet,
)
from apps.api_v2.utils.issue_modified import (
    changed_issue_ids,
    issue_modified,
    upper_bounds,
)
from apps.gcd.models import Issue
from apps.gcd.models.issue import issues_for_iso_week

# Bound the cursor selectivity probe independently of the page depth limit.
CURSOR_EDIT_THRESHOLD = 10_000


def validate_iso_week(value):
    """Validate an ISO week string in ``YYYY-Www`` form."""
    try:
        year_text, week_text = value.split('-W')
    except ValueError as exc:
        raise ValidationError(
            'Enter a valid ISO week in YYYY-Www format.',
        ) from exc
    if (
        len(year_text) != 4
        or len(week_text) != 2
        or not year_text.isdigit()
        or not week_text.isdigit()
    ):
        raise ValidationError('Enter a valid ISO week in YYYY-Www format.')
    try:
        date.fromisocalendar(int(year_text), int(week_text), 1)
    except ValueError as exc:
        raise ValidationError(
            'Enter a valid ISO week in YYYY-Www format.',
        ) from exc


class IssueModifiedFilter(django_filters.IsoDateTimeFilter):
    """Apply the existing date filters to the issue and its covers."""

    def filter(self, qs, value):
        """Match any source for lower bounds and all for upper bounds."""
        if value in EMPTY_VALUES:
            return qs
        if self.lookup_expr in ('gt', 'gte'):
            bounds = {'modified__' + self.lookup_expr: value}
            return qs.filter(pk__in=changed_issue_ids(**bounds))
        return qs.alias(change_time=issue_modified()).filter(
            **{'change_time__' + self.lookup_expr: value}
        )


class IssueFilterSet(TimestampFilterSet):
    """Filters for issue list endpoints."""

    delta_limit = None
    by_id = False

    def time_bounds(self):
        """Return time bounds for requests scoped only by time and variant."""
        active = {
            k: v
            for k, v in self.form.cleaned_data.items()
            if v not in EMPTY_VALUES
        }
        active.pop('variant_of', None)
        if all(k.startswith('modified__') for k in active):
            return active
        return None

    def filter_queryset(self, queryset):
        """Consider all time bounds together before limiting candidates."""
        bounds = self.time_bounds()
        if not bounds or (self.delta_limit is None and not self.by_id):
            return super().filter_queryset(queryset)

        variant = self.form.cleaned_data['variant_of']
        if variant is not None:
            queryset = queryset.filter(variant_of__isnull=not variant)
        # For a dense cursor range, walk the primary key directly. For a
        # sparse range, use the time indexes to avoid scanning every ID.
        if self.by_id:
            edits = Issue.objects.filter(deleted=False, **bounds)
            if edits.order_by()[CURSOR_EDIT_THRESHOLD:].exists():
                return queryset.filter(
                    **{'api_' + k: v for k, v in bounds.items()}
                )
        upper = {'api_' + k: v for k, v in upper_bounds(bounds).items()}
        ids = changed_issue_ids(
            limit=self.delta_limit, variant=variant, **bounds
        )
        return queryset.filter(pk__in=ids, **upper)

    modified__gt = IssueModifiedFilter(field_name='modified', lookup_expr='gt')
    modified__gte = IssueModifiedFilter(
        field_name='modified', lookup_expr='gte'
    )
    modified__lt = IssueModifiedFilter(field_name='modified', lookup_expr='lt')
    modified__lte = IssueModifiedFilter(
        field_name='modified', lookup_expr='lte'
    )
    series = IntegerFilter(field_name='series_id')
    variant_of = StrictBooleanFilter(method='filter_variant_of')
    key_date__gt = django_filters.CharFilter(
        field_name='key_date',
        lookup_expr='gt',
    )
    key_date__gte = django_filters.CharFilter(
        field_name='key_date',
        lookup_expr='gte',
    )
    key_date__lt = django_filters.CharFilter(
        field_name='key_date',
        lookup_expr='lt',
    )
    key_date__lte = django_filters.CharFilter(
        field_name='key_date',
        lookup_expr='lte',
    )
    on_sale_date__gt = django_filters.CharFilter(
        field_name='on_sale_date',
        lookup_expr='gt',
    )
    on_sale_date__gte = django_filters.CharFilter(
        field_name='on_sale_date',
        lookup_expr='gte',
    )
    on_sale_date__lt = django_filters.CharFilter(
        field_name='on_sale_date',
        lookup_expr='lt',
    )
    on_sale_date__lte = django_filters.CharFilter(
        field_name='on_sale_date',
        lookup_expr='lte',
    )
    on_sale_iso_week = django_filters.CharFilter(
        method='filter_on_sale_iso_week',
        validators=[validate_iso_week],
        label='On sale ISO week',
    )

    class Meta:
        """FilterSet metadata for issue filtering."""

        model = Issue
        fields = (
            'series',
            'number',
            'key_date__gt',
            'key_date__gte',
            'key_date__lt',
            'key_date__lte',
            'on_sale_date__gt',
            'on_sale_date__gte',
            'on_sale_date__lt',
            'on_sale_date__lte',
            'on_sale_iso_week',
            'isbn',
            'barcode',
            'variant_of',
        ) + TIMESTAMP_FILTER_FIELDS

    def filter_variant_of(self, queryset, name, value):
        """Filter by whether an issue is a variant."""
        del name
        return queryset.filter(variant_of__isnull=not value)

    def filter_on_sale_iso_week(self, queryset, name, value):
        """Filter issues to the Monday-Sunday window for an ISO week."""
        del name
        year_text, week_text = value.split('-W')
        week_qs, _monday, _sunday = issues_for_iso_week(
            int(year_text),
            int(week_text),
        )
        return queryset & week_qs
