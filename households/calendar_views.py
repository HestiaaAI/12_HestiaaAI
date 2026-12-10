"""Shared calendar, scoped to the actively selected household."""
import calendar as month_calendar
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .context import require_household
from .models import HouseEvent
from .services import locked_household, HouseholdError
from expenses.bill_calendar import month_calendar as recurring_bill_calendar


class EventForm(forms.ModelForm):
    class Meta:
        model = HouseEvent
        fields = ['title', 'kind', 'starts_at', 'ends_at', 'location', 'notes']
        labels = {'kind':'Event type', 'starts_at':'Starts', 'ends_at':'Ends'}
        widgets = {
            'starts_at':forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type':'datetime-local'}),
            'ends_at':forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type':'datetime-local'}),
            'notes':forms.Textarea(attrs={'rows':3}),
        }

    def clean(self):
        values = super().clean()
        if values.get('starts_at') and values.get('ends_at') and values['ends_at'] <= values['starts_at']:
            self.add_error('ends_at', 'End time must be after start time.')
        return values


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def calendar(request, event_id=None):
    actor = require_household(request)
    try:
        zone = ZoneInfo(actor.workspace.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        zone = timezone.get_default_timezone()
    with timezone.override(zone):
        return calendar_page(request, actor, event_id, zone)


def calendar_page(request, actor, event_id, zone):
    event = get_object_or_404(HouseEvent, pk=event_id, workspace=actor.workspace) if event_id else None
    if event and event.created_by_id != actor.pk and actor.role != 'OWNER':
        raise PermissionDenied('Only the event creator or a household owner can change this event.')
    form = EventForm(request.POST if request.method == 'POST' else None, instance=event)
    if request.method == 'POST':
        with transaction.atomic():
            try:
                workspace, actor, _ = locked_household(actor)
            except HouseholdError as exc:
                raise PermissionDenied(str(exc))
            if event:
                event = get_object_or_404(HouseEvent.objects.select_for_update(), pk=event.pk, workspace=workspace)
                if event.created_by_id != actor.pk and actor.role != 'OWNER':
                    raise PermissionDenied
                form.instance = event
            if request.POST.get('action') == 'delete':
                if event and request.POST.get('confirm') == 'yes':
                    event.delete()
                    messages.success(request, 'Calendar event deleted.')
                    return redirect('households:calendar')
                form.add_error(None, 'Confirm deletion before removing this event.')
            elif form.is_valid():
                saved = form.save(commit=False)
                saved.workspace = workspace
                if not saved.pk:
                    saved.created_by = actor
                saved.save()
                messages.success(request, 'Calendar event saved.')
                return redirect('households:calendar')
    today = timezone.localdate()
    try:
        first = date.fromisoformat(request.GET.get('month', today.strftime('%Y-%m')) + '-01')
        if not 1901 <= first.year <= 2099:
            raise ValueError
    except (ValueError, TypeError):
        first = today.replace(day=1)
    next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    previous = first - timedelta(days=1)
    events = list(HouseEvent.objects.filter(workspace=actor.workspace,
        starts_at__lt=datetime.combine(next_month, time.min, tzinfo=zone),
        ends_at__gt=datetime.combine(first, time.min, tzinfo=zone)).select_related('created_by'))
    for item in events:
        item.can_edit = item.created_by_id == actor.pk or actor.role == 'OWNER'
    calendar_bills = list(actor.workspace.recurring_bills.filter(active=True)
        .select_related('paid_by').prefetch_related('participants'))
    projected = recurring_bill_calendar(calendar_bills, first.year, first.month, today)
    bills_by_date = {
        cell['date']: cell['events']
        for week in projected['weeks'] for cell in week if cell['events']
    }
    bill_occurrences = sorted(
        (occurrence for occurrences in bills_by_date.values() for occurrence in occurrences),
        key=lambda occurrence: (occurrence['due'], occurrence['bill'].title.lower(), occurrence['bill'].pk),
    )
    weeks = []
    for week in month_calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month):
        cells = []
        for day in week:
            start = datetime.combine(day, time.min, tzinfo=zone)
            finish = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
            cells.append({'date':day, 'current':day.month == first.month, 'today':day == today,
                          'events':[e for e in events if e.starts_at < finish and e.ends_at > start] if day.month == first.month else [],
                          'bills':bills_by_date.get(day, []) if day.month == first.month else []})
        weeks.append(cells)
    return render(request, 'households/calendar.html', {'workspace':actor.workspace, 'form':form,
        'editing':event, 'month':first, 'previous_month':previous.strftime('%Y-%m'),
        'next_month':next_month.strftime('%Y-%m'), 'weeks':weeks, 'events':events,
        'calendar_bills':calendar_bills, 'bill_occurrences':bill_occurrences,
        'weekdays':['Mon','Tue','Wed','Thu','Fri','Sat','Sun'], 'calendar_timezone':zone})
