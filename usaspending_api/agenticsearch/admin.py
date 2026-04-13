import json

from django.contrib import admin
from django.db.models import Avg, Count, Q
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from usaspending_api.agenticsearch.models import SearchLog


def _pretty_json(value):
    """Return syntax-highlighted, formatted JSON as safe HTML."""
    if not value:
        return mark_safe("<em>—</em>")
    try:
        formatted = json.dumps(value, indent=2, default=str)
    except (TypeError, ValueError):
        formatted = str(value)
    escaped = formatted.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return mark_safe(f'<pre style="white-space:pre-wrap;font-size:12px;max-height:500px;overflow:auto">{escaped}</pre>')


@admin.register(SearchLog)
class SearchLogAdmin(admin.ModelAdmin):
    change_list_template = "admin/agenticsearch/searchlog/change_list.html"

    # ── List view ─────────────────────────────────────────────────────────────
    list_display = (
        "created_at",
        "short_question",
        "routed_endpoint_badges",
        "api_call_count",
        "latency_display",
        "status_badge",
    )
    list_filter = ("had_error", "created_at")
    search_fields = ("question", "answer", "error_detail")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_per_page = 50

    # ── Detail view ───────────────────────────────────────────────────────────
    readonly_fields = (
        "created_at",
        "question",
        "routed_endpoints_pretty",
        "router_latency_ms",
        "answer",
        "executor_latency_ms",
        "total_latency_ms",
        "api_call_count",
        "api_calls_pretty",
        "had_error",
        "error_detail",
    )
    fieldsets = (
        ("Request", {"fields": ("created_at", "question")}),
        (
            "Router",
            {
                "fields": ("routed_endpoints_pretty", "router_latency_ms"),
                "description": "Step 1 — Haiku classifies which endpoints to use.",
            },
        ),
        (
            "Executor",
            {
                "fields": ("answer", "executor_latency_ms"),
                "description": "Step 2 — Sonnet constructs payloads and synthesises an answer.",
            },
        ),
        (
            "API Calls",
            {
                "fields": ("api_call_count", "api_calls_pretty"),
                "description": "Live calls made against api.usaspending.gov.",
            },
        ),
        ("Outcome", {"fields": ("total_latency_ms", "had_error", "error_detail")}),
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    # ── List display helpers ──────────────────────────────────────────────────

    @admin.display(description="Question")
    def short_question(self, obj):
        q = obj.question
        if len(q) > 90:
            return format_html('<span title="{}">{}&hellip;</span>', q, q[:90])
        return q

    @admin.display(description="Endpoints")
    def routed_endpoint_badges(self, obj):
        if not obj.routed_endpoints:
            return mark_safe("<em style='color:#999'>none</em>")
        badges = []
        for key in obj.routed_endpoints:
            color = "#0066cc"
            if key.startswith("disaster"):
                color = "#c0392b"
            elif key.startswith("agency"):
                color = "#27ae60"
            elif key.startswith("autocomplete"):
                color = "#8e44ad"
            badges.append(
                f'<span style="background:{color};color:#fff;padding:2px 6px;'
                f'border-radius:3px;font-size:11px;margin-right:3px">{key}</span>'
            )
        return mark_safe(" ".join(badges))

    @admin.display(description="Latency")
    def latency_display(self, obj):
        if obj.total_latency_ms is None:
            return "—"
        ms = obj.total_latency_ms
        color = "#27ae60" if ms < 5000 else "#e67e22" if ms < 15000 else "#c0392b"
        seconds = f"{ms / 1000:.1f}s"
        return format_html(
            '<span style="color:{};font-weight:bold">{}</span>',
            color,
            seconds,
        )

    @admin.display(description="Status")
    def status_badge(self, obj):
        if obj.had_error:
            return format_html(
                '<span style="background:#c0392b;color:#fff;padding:2px 8px;border-radius:3px">ERROR</span>'
            )
        return format_html(
            '<span style="background:#27ae60;color:#fff;padding:2px 8px;border-radius:3px">OK</span>'
        )

    # ── Detail readonly field renderers ───────────────────────────────────────

    @admin.display(description="Routed Endpoints")
    def routed_endpoints_pretty(self, obj):
        return _pretty_json(obj.routed_endpoints)

    @admin.display(description="API Calls (full detail)")
    def api_calls_pretty(self, obj):
        return _pretty_json(obj.api_calls)

    # ── Changelist override to inject summary stats ───────────────────────────

    def changelist_view(self, request, extra_context=None):
        qs = SearchLog.objects.all()
        total = qs.count()
        errors = qs.filter(had_error=True).count()
        avg_latency = qs.filter(total_latency_ms__isnull=False).aggregate(
            avg=Avg("total_latency_ms")
        )["avg"]

        # Top 5 routed endpoints by frequency (requires JSON aggregation via Python)
        # We pull just the routed_endpoints column to avoid loading full objects
        endpoint_counts: dict[str, int] = {}
        for row in qs.values_list("routed_endpoints", flat=True):
            for key in row or []:
                endpoint_counts[key] = endpoint_counts.get(key, 0) + 1
        top_endpoints = sorted(endpoint_counts.items(), key=lambda x: -x[1])[:5]

        stats = {
            "total_searches": total,
            "error_count": errors,
            "error_rate": f"{(errors / total * 100):.1f}%" if total else "—",
            "avg_latency": f"{avg_latency / 1000:.1f}s" if avg_latency else "—",
            "top_endpoints": top_endpoints,
        }
        extra_context = extra_context or {}
        extra_context["search_stats"] = stats
        return super().changelist_view(request, extra_context=extra_context)
