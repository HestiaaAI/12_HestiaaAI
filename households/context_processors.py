def household_context(request):
    membership = getattr(request, 'active_membership', None)
    unread_household_notifications = False
    if membership and membership.role == 'OWNER':
        from django.utils import timezone
        unread_household_notifications = membership.issued_invitations.filter(
            workspace=membership.workspace,
            accepted_at__gte=timezone.now() - timezone.timedelta(days=7),
        ).exists()
    return {
        'active_household': getattr(request, 'active_household', None),
        'active_membership': membership,
        'household_memberships': getattr(request, 'household_memberships', ()),
        'can_manage_household': bool(membership and membership.role == 'OWNER'),
        'unread_household_notifications': unread_household_notifications,
    }
