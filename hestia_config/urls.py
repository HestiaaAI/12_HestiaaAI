"""
URL configuration for hestia_config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from expenses.notification_views import service_worker, manifest
from django.contrib import admin
from django.urls import include, path

from analytics.dashboard import dashboard as ai_analytics_dashboard
from api.views import product_compare_page
from hestia_config.views import HomePageView
from workflows.ask_hestia_views import ask_hestia_page

urlpatterns = [
    path("community/", include("community.urls")),
    path("analytics/ai/", ai_analytics_dashboard, name="ai-analytics"),
    path("groceries/", include("inventory.urls")),
    path("tasks/ask/", ask_hestia_page, name="ask-hestia"),
    path("households/", include("households.urls")),
    path("hestia-worker.js",service_worker),
    path("hestia.webmanifest",manifest),
    path("expenses/", include("expenses.urls")),
    path("", HomePageView.as_view(), name="home"),
    path("accounts/", include("households.auth_urls")),
    path("accounts/", include("households.account_routes")),
    path("accounts/3rdparty/", include("allauth.socialaccount.urls")),
    path("accounts/", include("allauth.socialaccount.providers.google.urls")),
    path("admin/", admin.site.urls),
    path("lookup/", product_compare_page, name="product-lookup"),
    path("tasks/manage/", include("workflows.forms_urls")),
    path("tasks/ai/", include("workflows.ai_urls")),
    path("tasks/", include("workflows.urls")),
]
