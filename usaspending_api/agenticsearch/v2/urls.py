from django.urls import re_path

from usaspending_api.agenticsearch.v2.views import AgenticSearchToolView, AgenticSearchView

urlpatterns = [
    re_path(r"^$", AgenticSearchView.as_view()),
    re_path(r"^tool/$", AgenticSearchToolView.as_view()),
]
