from django.urls import re_path

from usaspending_api.agenticsearch.v2.views import AgenticSearchView

urlpatterns = [
    re_path(r"^$", AgenticSearchView.as_view()),
]
