# SPDX-FileCopyrightText: Grand Comics Database contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Viewsets for v2 issue endpoints."""

from django.db.models import Prefetch
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    extend_schema,
)

from apps.api_v2.filters.issues import IssueFilterSet
from apps.api_v2.pagination import V2IssuePageNumberPagination
from apps.api_v2.serializers.issues import (
    IssueDetailSerializer,
    IssueListSerializer,
)
from apps.api_v2.utils.conditional import (
    cached_last_modified,
    condition,
    etag_from_last_modified,
)
from apps.api_v2.utils.issue_modified import (
    issue_modified,
    latest_issue_change,
    materialized_ids,
)
from apps.api_v2.views import GCDBaseViewSet
from apps.gcd.models import (
    Cover,
    Issue,
    IssueCredit,
    PublisherCodeNumber,
    Story,
    StoryCredit,
)


def _issue_timestamp(request, *, pk=None, **kwargs):
    """Use the same issue timestamps for the response and its validators."""
    qs = Issue.objects.filter(deleted=False).annotate(
        api_modified=issue_modified()
    )
    filters = IssueFilterSet(request.GET, queryset=qs)
    if not filters.is_valid():
        return None
    if pk is not None:
        return (
            filters.qs.filter(pk=pk)
            .values_list('api_modified', flat=True)
            .first()
        )

    bounds = filters.time_bounds()
    if bounds is not None:
        return latest_issue_change(
            bounds, filters.form.cleaned_data['variant_of']
        )
    return (
        filters.qs.order_by('-api_modified')
        .values_list('api_modified', flat=True)
        .first()
    )


issue_last_modified = cached_last_modified(Issue, _issue_timestamp)
issue_etag = etag_from_last_modified(issue_last_modified)

ACTIVE_ISSUE_CREDIT_PREFETCH = Prefetch(
    'credits',
    queryset=IssueCredit.objects.filter(deleted=False).select_related(
        'creator',
        'credit_type',
    ),
    to_attr='active_credit_list',
)
ACTIVE_COVER_PREFETCH = Prefetch(
    'cover_set',
    queryset=Cover.objects.filter(deleted=False).order_by('position', 'id'),
    to_attr='active_cover_list',
)
ACTIVE_PUBLISHER_CODE_NUMBER_PREFETCH = Prefetch(
    'code_number',
    queryset=PublisherCodeNumber.objects.filter(
        deleted=False,
        number_type_id=1,
    )
    .only('id', 'issue_id', 'number', 'number_type_id')
    .order_by('id'),
    to_attr='active_publisher_code_number_list',
)
ACTIVE_VARIANT_COVER_PREFETCH = Prefetch(
    'variant_of__cover_set',
    queryset=Cover.objects.filter(deleted=False).order_by('position', 'id'),
    to_attr='active_cover_list',
)
ACTIVE_STORY_CREDIT_PREFETCH = Prefetch(
    'credits',
    queryset=StoryCredit.objects.filter(deleted=False).select_related(
        'creator',
        'credit_type',
    ),
    to_attr='active_credit_list',
)
ACTIVE_STORY_PREFETCH = Prefetch(
    'story_set',
    queryset=Story.objects.filter(deleted=False)
    .select_related('type')
    .prefetch_related(
        'keywords',
        ACTIVE_STORY_CREDIT_PREFETCH,
    )
    .order_by('sequence_number', 'id'),
    to_attr='active_story_list',
)

ISSUE_BROWSE_ORDERING = (
    'series_id',
    'sort_code',
    'id',
)
ISSUE_MODIFIED_DELTA_ORDERING = (
    'api_modified',
    'id',
)
ISSUE_VARIANT_ORDERING = (
    'variant_of_id',
    'sort_code',
    'id',
)
ISSUE_MODIFIED_QUERY_PARAMS = frozenset(
    {
        'modified__gt',
        'modified__gte',
        'modified__lt',
        'modified__lte',
    }
)

ISSUE_ON_SALE_SCHEMA_PARAMETERS = [
    OpenApiParameter(
        name='on_sale_date__gte',
        type=OpenApiTypes.DATE,
        location=OpenApiParameter.QUERY,
        description=(
            'Filter issues with on_sale_date on or after this date. '
            'Use with on_sale_date__lte for a Monday-Sunday range.'
        ),
        examples=[
            OpenApiExample(
                'rangeStart',
                value='2025-03-17',
            ),
        ],
    ),
    OpenApiParameter(
        name='on_sale_date__lte',
        type=OpenApiTypes.DATE,
        location=OpenApiParameter.QUERY,
        description=(
            'Filter issues with on_sale_date on or before this date. '
            'Use with on_sale_date__gte for a Monday-Sunday range.'
        ),
        examples=[
            OpenApiExample(
                'rangeEnd',
                value='2025-03-23',
            ),
        ],
    ),
    OpenApiParameter(
        name='on_sale_iso_week',
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description=(
            'Convenience ISO-week filter in YYYY-Www format. '
            'Equivalent to the Monday-Sunday on_sale_date range for '
            'that week.'
        ),
        examples=[
            OpenApiExample(
                'isoWeek',
                value='2025-W12',
            ),
        ],
    ),
]


class IssueFilterBackend(DjangoFilterBackend):
    """Bound simple sync requests only when paging by modification time."""

    def get_filterset(self, request, queryset, view):
        """Only time-ordered pages can use a cutoff on the modified index."""
        filters = super().get_filterset(request, queryset, view)
        if (
            view.action == 'list'
            and filters.is_valid()
            and filters.time_bounds()
        ):
            filters.delta_limit = view.paginator.delta_limit(request)
            filters.by_id = (
                view.paginator.cursor_query_param in request.query_params
            )
        return filters


class IssueViewSet(GCDBaseViewSet):
    """Read-only issue endpoints for the public v2 API surface."""

    queryset = (
        Issue.objects.select_related(
            'series',
            'indicia_publisher',
            'variant_of',
        )
        .annotate(api_modified=issue_modified())
        .prefetch_related(
            'brand_emblem',
            'keywords',
            ACTIVE_ISSUE_CREDIT_PREFETCH,
            ACTIVE_COVER_PREFETCH,
            ACTIVE_PUBLISHER_CODE_NUMBER_PREFETCH,
            ACTIVE_VARIANT_COVER_PREFETCH,
        )
        .order_by(*ISSUE_BROWSE_ORDERING)
    )
    filter_backends = (IssueFilterBackend,)
    filterset_class = IssueFilterSet
    pagination_class = V2IssuePageNumberPagination

    def get_queryset(self):
        """Add the nested story prefetch for detail requests only."""
        queryset = super().get_queryset()
        if self.action == 'retrieve':
            queryset = queryset.prefetch_related(ACTIVE_STORY_PREFETCH)
        if self.action == 'list' and any(
            self.request.query_params.get(param)
            for param in ISSUE_MODIFIED_QUERY_PARAMS
        ):
            queryset = queryset.order_by(*ISSUE_MODIFIED_DELTA_ORDERING)
        elif self.action == 'list' and (
            self.request.query_params.get('variant_of', '').lower() == 'true'
        ):
            queryset = queryset.order_by(*ISSUE_VARIANT_ORDERING)
        return queryset

    def fetch_delta_page(self, window):
        """Sort only IDs and times for the issues skipped by the offset.

        The subquery retains all filters, ordering and the extra row used
        for the next link. Load related objects for that page only, in the
        same SQL statement and the same public order.
        """
        ids = materialized_ids(window.values('pk'))
        return self.get_queryset().filter(pk__in=ids)

    def should_skip_exact_count(self, request):
        """Skip exact pagination counts for broad modified delta requests."""
        return any(
            request.query_params.get(param)
            for param in ISSUE_MODIFIED_QUERY_PARAMS
        )

    def get_serializer_class(self):
        """Switch to the detail serializer for retrieve requests."""
        if self.action == 'retrieve':
            return IssueDetailSerializer
        return IssueListSerializer

    @condition(
        etag_func=issue_etag,
        last_modified_func=issue_last_modified,
    )
    @extend_schema(parameters=ISSUE_ON_SALE_SCHEMA_PARAMETERS)
    def list(self, request, *args, **kwargs):
        """Return a filtered, paginated issue collection."""
        return super().list(request, *args, **kwargs)

    @condition(
        etag_func=issue_etag,
        last_modified_func=issue_last_modified,
    )
    def retrieve(self, request, *args, **kwargs):
        """Return a single issue detail record."""
        return super().retrieve(request, *args, **kwargs)
