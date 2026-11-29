from django.views.generic import TemplateView
from django.shortcuts import redirect


class HomePageView(TemplateView):
    """Root page at / so the site does not 404 at the home URL."""

    template_name = "home.html"

    def get(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            if request.active_membership:
                from .home_dashboard import dashboard
                return dashboard(request)
            return redirect('households:list' if request.household_memberships else 'households:onboarding')
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login('/')
        from .home_dashboard import home_action
        return home_action(request)
