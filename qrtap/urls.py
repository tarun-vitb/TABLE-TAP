from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include
from django.contrib.auth import views as auth_views
from core import views as core_views
urlpatterns = [
    path("admin/", admin.site.urls),
    path("", core_views.home, name="home"),
    path("signup/", core_views.signup, name="signup"),
    path("how-it-works/", core_views.info_page, {"page": "how-it-works"}, name="how_it_works"),
    path("features/", core_views.info_page, {"page": "features"}, name="features"),
    path("pricing/", core_views.info_page, {"page": "pricing"}, name="pricing"),
    path("help/", core_views.help_page, name="help"),
    path("profile/", core_views.profile, name="profile"),
    path("login/", auth_views.LoginView.as_view(template_name="core/login.html", extra_context={"show_demo_login": settings.DEBUG}), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("core.urls")),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
