"""Personal daily home; household management stays in its dedicated tabs."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from django.core.exceptions import PermissionDenied
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.db import transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from expenses.insights import household_today, household_zone
from households.context import require_household
from households.models import HouseEvent
from households.services import locked_household, HouseholdError
from inventory.models import GroceryBatch
from expenses.models import RecurringBill
from workflows.models import TaskOccurrence, Assignment
from workflows.task_workflow import active_assignment, start_occurrence, complete_occurrence


def dashboard(request):
    actor=require_household(request);workspace=actor.workspace
    zone=household_zone(workspace);day=household_today(workspace)
    start=datetime.combine(day,time.min,zone);end=datetime.combine(day+timedelta(days=1),time.min,zone)
    occurrences=TaskOccurrence.objects.filter(task__workspace=workspace,task__recurring_bill__isnull=True,due_at__gte=start,due_at__lt=end).exclude(state__in=['CANCELLED','SKIPPED']).select_related('task').prefetch_related(Prefetch('assignments',queryset=Assignment.objects.order_by('-attempt_number'),to_attr='home_assignments')).order_by('due_at','pk')
    chores=[];done=0
    for occurrence in occurrences:
        assignment=next((a for a in occurrence.home_assignments if a.state not in ['DECLINED','WITHDRAWN','REASSIGNED']),None)
        if not assignment or assignment.offered_to_membership_id!=actor.pk:continue
        if occurrence.state=='REPORTED_COMPLETE':done+=1
        elif assignment.state=='ACCEPTED':chores.append(occurrence)
    today_events = HouseEvent.objects.filter(
        workspace=workspace, starts_at__lt=end, ends_at__gt=start
    ).order_by('starts_at', 'pk')
    today_bills = list(RecurringBill.objects.filter(
        workspace=workspace, active=True, next_due=day
    ).filter(Q(paid_by=actor) | Q(participants=actor)).distinct().prefetch_related('participants'))
    for bill in today_bills:
        bill.home_amount = Decimal(bill.amount_cents) / 100
    heads_up=None
    if GroceryBatch.objects.filter(workspace=workspace,state='active',expires_on=day).exists():
        heads_up={'title':'A little nudge from the fridge','text':'An item reaches its saved use-by date today. Check the package before using it.','url':'groceries:list'}
    with timezone.override(zone):
        return render(request,'home_dashboard.html',{'workspace':workspace,'actor':actor,'day':day,'today_chores':chores,'done_count':done,'total_count':done+len(chores),'heads_up':heads_up,'today_events':today_events,'today_bills':today_bills})


@login_required
def home_action(request):
    actor=require_household(request)
    try:occurrence_id=int(request.POST.get('occurrence',''))
    except (ValueError,TypeError):raise Http404
    with transaction.atomic():
        try:_,actor,_=locked_household(actor)
        except HouseholdError:raise PermissionDenied
        occurrence=get_object_or_404(TaskOccurrence.objects.select_for_update().select_related('task'),pk=occurrence_id,task__workspace=actor.workspace)
        assignment=active_assignment(occurrence)
        day=household_today(actor.workspace);zone=household_zone(actor.workspace)
        if not assignment or assignment.offered_to_membership_id!=actor.pk or assignment.state!='ACCEPTED' or not occurrence.due_at or timezone.localdate(occurrence.due_at,zone)!=day:raise PermissionDenied
        action=request.POST.get('action')
        if occurrence.state=='REPORTED_COMPLETE':return redirect('home')
        if occurrence.state not in ['OPEN','OFFER_PENDING','ASSIGNED','IN_PROGRESS','OVERDUE']:raise PermissionDenied
        if action=='start':start_occurrence(occurrence)
        elif action=='complete':complete_occurrence(occurrence)
        else:raise PermissionDenied
    return redirect('home')
