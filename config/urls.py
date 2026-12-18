from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.i18n import JavaScriptCatalog

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("jsi18n/", JavaScriptCatalog.as_view(packages=["cup"]), name="javascript-catalog"),
    path("", include("cup.urls")),
]
if settings.DEV_TOOLS:
    urlpatterns.append(path("dev/", include("devtools.urls")))
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
