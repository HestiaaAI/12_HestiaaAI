"""House life: consent-led help, versioned rules and deliberately scoped signals."""
from datetime import timedelta
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .context import require_household
from .models import HouseRule, RuleAcknowledgment, HouseStatus, HouseEvent, GuestConcern, HouseHelpOffer, SharingCircle
from .services import locked_household, HouseholdError
from workflows.models import TaskOccurrence
from workflows.task_workflow import active_assignment, assign_occurrence


class StatusForm(forms.ModelForm):
    hours=forms.TypedChoiceField(choices=[(4,'4 hours'),(12,'12 hours'),(24,'One day'),(72,'3 days'),(168,'One week')],coerce=int,initial=24,label='Automatically clear after')
    class Meta:
        model=HouseStatus
        fields=['message','visibility']
        labels={'message':'What would help roommates know?','visibility':'Share with'}
        widgets={'message':forms.TextInput(attrs={'placeholder':'Exam tomorrow · a quiet evening would help'})}
    def __init__(self,*args,members,actor,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['visibility'].initial='ONLY_ME'
        self.fields['readers']=forms.ModelMultipleChoiceField(queryset=members.exclude(pk=actor.pk),required=False,widget=forms.CheckboxSelectMultiple,label='Selected roommates')
    def clean(self):
        data=super().clean()
        if data.get('visibility')=='SELECTED' and not data.get('readers'):self.add_error('readers','Choose at least one roommate.')
        return data


def available_occurrences(workspace):
    return TaskOccurrence.objects.filter(task__workspace=workspace,state__in=['OPEN','OFFER_PENDING','ASSIGNED','IN_PROGRESS','OVERDUE']).select_related('task')


def mutate(request, actor, members):
    data=request.POST;action=data.get('action')
    active={m.pk:m for m in members if m.is_active and m.user_id and m.user.is_active}
    def pk(key):
        try:return int(data.get(key,0))
        except (ValueError,TypeError):raise ValidationError('Reload and choose a valid item.')
    if action=='status':
        form=StatusForm(data,members=actor.workspace.memberships.filter(pk__in=active),actor=actor)
        if not form.is_valid():raise ValidationError(' '.join(str(e) for errors in form.errors.values() for e in errors))
        value=form.cleaned_data
        status,_=HouseStatus.objects.update_or_create(member=actor,defaults={'message':value['message'],'visibility':value['visibility'],'expires_at':timezone.now()+timedelta(hours=value['hours'])})
        status.readers.set(value['readers'] if value['visibility']=='SELECTED' else [])
    elif action=='clear-status':HouseStatus.objects.filter(member=actor).delete()
    elif action=='rule':
        if actor.role!='OWNER':raise PermissionDenied
        rule=get_object_or_404(HouseRule.objects.select_for_update(),pk=pk('rule'),workspace=actor.workspace) if data.get('rule') else HouseRule(workspace=actor.workspace)
        if rule.pk and rule.version!=pk('version'):raise ValidationError('This rule changed. Reload before editing.')
        rule.title=data.get('title','').strip();rule.body=data.get('body','').strip()
        if not rule.title or not rule.body:raise ValidationError('Add a title and the house agreement.')
        if rule.pk:rule.version+=1
        rule.full_clean();rule.save()
    elif action=='ack':
        rule=get_object_or_404(HouseRule.objects.select_for_update(),pk=pk('rule'),workspace=actor.workspace)
        if rule.version!=pk('version'):raise ValidationError('The rule changed. Read the latest version before acknowledging.')
        RuleAcknowledgment.objects.update_or_create(rule=rule,member=actor,defaults={'version':rule.version})
    elif action=='concern':
        event=get_object_or_404(HouseEvent,pk=pk('event'),workspace=actor.workspace,kind__in=['guests','party'],ends_at__gt=timezone.now())
        if event.created_by_id not in active:raise ValidationError('This host is no longer available.')
        text=data.get('message','').strip()
        if not text or len(text)>1000:raise ValidationError('Write a concern in 1–1,000 characters.')
        GuestConcern.objects.create(event=event,member=actor,message=text)
    elif action=='offer':
        recipient=active.get(pk('recipient'))
        if not recipient or recipient.pk==actor.pk:raise ValidationError('Choose another active roommate.')
        event=None;occurrence=None;snapshot=None
        if data.get('event'):
            event=get_object_or_404(HouseEvent,pk=pk('event'),workspace=actor.workspace,kind__in=['guests','party'],ends_at__gt=timezone.now(),created_by=recipient)
        elif data.get('occurrence'):
            occurrence=get_object_or_404(available_occurrences(actor.workspace).select_for_update(),pk=pk('occurrence'))
            assignment=active_assignment(occurrence)
            if not assignment or assignment.offered_to_membership_id!=recipient.pk:raise ValidationError('This chore has changed. Reload before offering help.')
            snapshot=assignment.pk
        else:raise ValidationError('Choose a guest plan or an assigned chore.')
        text=data.get('message','').strip()
        if not text or len(text)>240:raise ValidationError('Describe your offer in 1–240 characters.')
        HouseHelpOffer.objects.create(offered_by=actor,recipient=recipient,event=event,occurrence=occurrence,assignment_id_snapshot=snapshot,message=text)
    elif action=='respond':
        offer=get_object_or_404(HouseHelpOffer.objects.select_for_update(),pk=pk('offer'),recipient=actor,recipient__workspace=actor.workspace)
        if offer.state!='pending':return
        decision=data.get('decision')
        if decision not in ['accepted','declined']:raise ValidationError('Accept or decline the offer.')
        if offer.offered_by_id not in active:raise ValidationError('The volunteer is no longer a household member.')
        if decision=='accepted' and offer.occurrence_id:
            occurrence=get_object_or_404(available_occurrences(actor.workspace).select_for_update(),pk=offer.occurrence_id)
            current=active_assignment(occurrence)
            if not current or current.pk!=offer.assignment_id_snapshot or current.offered_to_membership_id!=actor.pk:raise ValidationError('The chore assignment changed. Ask for a new offer.')
            assign_occurrence(occurrence,assignee=active[offer.offered_by_id],proposed_by=actor)
        if decision=='accepted' and offer.event_id and not HouseEvent.objects.filter(pk=offer.event_id,workspace=actor.workspace,created_by=actor,ends_at__gt=timezone.now()).exists():raise ValidationError('This guest plan changed or ended. Ask for a new offer.')
        offer.state=decision;offer.save(update_fields=['state'])
    else:raise ValidationError('Choose a valid action.')


@login_required
@never_cache
@require_http_methods(['GET','POST'])
def house_life(request):
    actor=require_household(request)
    if request.method=='POST':
        try:
            with transaction.atomic():
                _,actor,members=locked_household(actor)
                mutate(request,actor,members)
            messages.success(request,'Saved. Thanks for keeping the house in the loop.')
        except (ValidationError,HouseholdError) as exc:messages.error(request,' '.join(exc.messages) if isinstance(exc,ValidationError) else 'Your household access changed. Reload to continue.')
        return redirect('households:life')
    members=actor.workspace.memberships.filter(is_active=True,user__is_active=True).select_related('user__hestia_avatar')
    statuses=HouseStatus.objects.filter(member__workspace=actor.workspace,member__is_active=True,member__user__is_active=True,expires_at__gt=timezone.now()).filter(Q(member=actor)|Q(visibility='HOUSEHOLD')|Q(visibility='SELECTED',readers=actor)).select_related('member__user__hestia_avatar').distinct()
    rules=list(HouseRule.objects.filter(workspace=actor.workspace).order_by('pk'))
    acks={a.rule_id:a.version for a in RuleAcknowledgment.objects.filter(member=actor,rule__in=rules)}
    for rule in rules:rule.acknowledged=acks.get(rule.pk)==rule.version
    events=list(HouseEvent.objects.filter(workspace=actor.workspace,ends_at__gt=timezone.now()).select_related('created_by').order_by('starts_at')[:30])
    cleanup_offers=HouseHelpOffer.objects.filter(event__in=events,state='accepted').select_related('offered_by')
    cleanup_by_event={}
    for offer in cleanup_offers:cleanup_by_event.setdefault(offer.event_id,[]).append(offer)
    for event in events:event.cleanup=cleanup_by_event.get(event.pk,[])
    concerns=GuestConcern.objects.filter(event__workspace=actor.workspace).filter(Q(member=actor)|Q(event__created_by=actor)).select_related('member','event').order_by('-created_at')
    offers=HouseHelpOffer.objects.filter(recipient__workspace=actor.workspace).filter(Q(recipient=actor)|Q(offered_by=actor)).select_related('offered_by','recipient','event','occurrence__task').order_by('-created_at')[:50]
    chores=[]
    from django.db.models import Prefetch
    from workflows.models import Assignment
    active_members={m.pk:m for m in members}
    for occurrence in available_occurrences(actor.workspace).prefetch_related(Prefetch('assignments',queryset=Assignment.objects.order_by('-attempt_number'),to_attr='life_assignments'))[:100]:
        assignment=next((a for a in occurrence.life_assignments if a.state not in ['DECLINED','WITHDRAWN','REASSIGNED']),None)
        if assignment and assignment.offered_to_membership_id!=actor.pk and assignment.offered_to_membership_id in active_members:chores.append({'occurrence':occurrence,'recipient':active_members[assignment.offered_to_membership_id]})
    return render(request,'households/life.html',{'workspace':actor.workspace,'actor':actor,'members':members,'statuses':statuses,'rules':rules,'events':events,'concerns':concerns,'offers':offers,'chores':chores,'status_form':StatusForm(members=members,actor=actor),'owner':actor.role=='OWNER'})
