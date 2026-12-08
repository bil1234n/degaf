import django_filters
from django.db.models import Q

from .models import WorkerProfile


class WorkerFilter(django_filters.FilterSet):
    category = django_filters.CharFilter(method="filter_category", help_text="Category id or slug")
    city = django_filters.CharFilter(field_name="city", lookup_expr="iexact")
    sub_city = django_filters.CharFilter(field_name="sub_city", lookup_expr="iexact")
    min_rating = django_filters.NumberFilter(field_name="average_rating", lookup_expr="gte")
    min_rate = django_filters.NumberFilter(field_name="rate", lookup_expr="gte")
    max_rate = django_filters.NumberFilter(field_name="rate", lookup_expr="lte")
    min_experience = django_filters.NumberFilter(field_name="years_of_experience", lookup_expr="gte")
    verified = django_filters.BooleanFilter(method="filter_verified")
    qualification = django_filters.CharFilter(method="filter_qualification",
                                              help_text="Comma separated, e.g. degree,masters")
    has_education = django_filters.BooleanFilter(method="filter_education")
    agency = django_filters.NumberFilter(field_name="agency_id")
    under_agency = django_filters.BooleanFilter(
        field_name="agency", lookup_expr="isnull", exclude=True,
        help_text="true = only workers under an agency/company",
    )

    class Meta:
        model = WorkerProfile
        fields = ("qualification_level", "employment_type", "is_available", "price_unit", "is_featured")

    def filter_category(self, qs, name, value):
        if value.isdigit():
            return qs.filter(Q(categories__id=value) | Q(primary_category_id=value)).distinct()
        return qs.filter(Q(categories__slug=value) | Q(primary_category__slug=value)).distinct()

    def filter_qualification(self, qs, name, value):
        levels = [v.strip() for v in value.split(",") if v.strip()]
        return qs.filter(qualification_level__in=levels) if levels else qs

    def filter_verified(self, qs, name, value):
        status = WorkerProfile.Verification.VERIFIED
        return qs.filter(verification_status=status) if value else qs.exclude(verification_status=status)

    def filter_education(self, qs, name, value):
        skilled = WorkerProfile.Qualification.SKILLED
        return qs.exclude(qualification_level=skilled) if value else qs.filter(qualification_level=skilled)
