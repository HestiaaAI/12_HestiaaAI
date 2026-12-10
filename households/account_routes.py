"""Allauth's internal reverse names, restricted to the shipped account flow.

The accounts namespace in auth_urls remains the public project interface.
"""
from allauth.account import views
from django.urls import path, re_path
from django.contrib.auth.views import LogoutView
from .account_views import ConfirmEmailView, LoginView, SignupView

urlpatterns = [
    path("login/", LoginView.as_view(), name="account_login"),
    path("signup/", SignupView.as_view(), name="account_signup"),
    path("logout/", LogoutView.as_view(next_page="accounts:login"), name="account_logout"),
    path("confirm-email/", views.EmailVerificationSentView.as_view(), name="account_email_verification_sent"),
    path("confirm-email/<str:key>/", ConfirmEmailView.as_view(), name="account_confirm_email"),
    path("inactive/", views.AccountInactiveView.as_view(), name="account_inactive"),
    path("password/reset/", views.password_reset, name="account_reset_password"),
    path("password/reset/done/", views.password_reset_done, name="account_reset_password_done"),
    re_path(r"^password/reset/key/(?P<uidb36>[0-9A-Za-z]+)-(?P<key>.+)/$", views.password_reset_from_key, name="account_reset_password_from_key"),
    path("password/reset/key/done/", views.password_reset_from_key_done, name="account_reset_password_from_key_done"),
]
