from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views


app_name = "workbench"

urlpatterns = [
    path("", views.home, name="home"),
    path("login/", views.login_view, name="login"),
    path("register/", views.register_view, name="register"),
    path("logout/", LogoutView.as_view(next_page="workbench:login"), name="logout"),
    path("runs/<int:pk>/", views.run_live, name="run_live"),
    path("runs/<int:pk>/status/", views.run_status, name="run_status"),
    path("runs/<int:pk>/cancel/", views.run_cancel, name="run_cancel"),
    path("projects/<int:pk>/", views.project_detail, name="project_detail"),
    path("projects/<int:pk>/rerun/", views.project_rerun, name="project_rerun"),
    path("projects/<int:pk>/upload-material/", views.project_upload, name="project_upload"),
    path("evidence/visuals/<int:pk>/", views.evidence_visual, name="evidence_visual"),
    path("projects/<int:pk>/share/", views.project_share_create, name="project_share_create"),
    path("shares/<int:pk>/revoke/", views.share_revoke, name="share_revoke"),
    path("s/<str:token>/", views.share_view, name="share_view"),
    path("s/<str:token>/visuals/<int:pk>/", views.share_visual, name="share_visual"),
    path("profile/", views.profile_view, name="profile"),
    path("practices/", views.practice_index, name="practice_index"),
    path("practices/new/<int:run_id>/", views.practice_create, name="practice_create"),
    path("practices/<int:pk>/", views.practice_detail, name="practice_detail"),
    path("evidence/", views.evidence_index, name="evidence_index"),
    path("ops/", views.ops_dashboard, name="ops"),
    path("healthz", views.healthz, name="healthz"),
]
