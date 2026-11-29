from datetime import datetime, time, timedelta
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from households.models import Workspace, Membership
from workflows.models import Task, TaskOccurrence, Assignment
from expenses.insights import household_today, household_zone


class HomeDashboardTests(TestCase):
    def setUp(self):
        self.home=Workspace.objects.create(name='Maple',timezone='America/Chicago')
        self.user=get_user_model().objects.create_user(username='home-user')
        self.member=Membership.objects.create(workspace=self.home,user=self.user,display_name='Home user')
        self.client.force_login(self.user)
        self.start=datetime.combine(household_today(self.home),time(12),household_zone(self.home))
    def occurrence(self,title,day=0,workspace=None,state='OPEN'):
        task=Task.objects.create(workspace=workspace or self.home,title=title)
        occurrence=TaskOccurrence.objects.create(task=task,due_at=self.start+timedelta(days=day),state=state)
        Assignment.objects.create(task_occurrence=occurrence,offered_to_membership=self.member,state='ACCEPTED')
        return occurrence
    def test_only_my_unfinished_today_chores_without_truncation(self):
        for n in range(17):self.occurrence(f'Today chore {n}')
        self.occurrence('Earlier chore',day=-1)
        self.occurrence('Tomorrow chore',day=1)
        self.occurrence('Done chore',state='REPORTED_COMPLETE')
        response=self.client.get(reverse('home'))
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(response.context['today_chores']),17)
        self.assertContains(response,'Today chore 16')
        self.assertNotContains(response,'Earlier chore')
        self.assertEqual(response.context['done_count'],1)
        self.assertNotContains(response,'Tomorrow chore')
        self.assertNotContains(response,'Done chore')
    def test_other_household_never_appears(self):
        other=Workspace.objects.create(name='Other')
        self.occurrence('Foreign private chore',workspace=other)
        self.assertNotContains(self.client.get(reverse('home')),'Foreign private chore')
    def test_new_account_keeps_onboarding(self):
        self.member.delete()
        self.assertRedirects(self.client.get(reverse('home')),reverse('households:onboarding'))

    def test_roommate_chores_hidden_and_cannot_be_changed(self):
        roommate=get_user_model().objects.create_user(username='roommate')
        member=Membership.objects.create(workspace=self.home,user=roommate,display_name='Roommate')
        occurrence=self.occurrence('Roommate chore')
        occurrence.assignments.update(offered_to_membership=member)
        self.assertNotContains(self.client.get(reverse('home')),'Roommate chore')
        self.assertEqual(self.client.post(reverse('home'),{'occurrence':occurrence.pk,'action':'complete'}).status_code,403)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.state,'OPEN')

    def test_start_done_and_progress(self):
        occurrence=self.occurrence('Wash dishes')
        self.assertEqual(self.client.post(reverse('home'),{'occurrence':occurrence.pk,'action':'start'}).status_code,302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.state,'IN_PROGRESS')
        self.client.post(reverse('home'),{'occurrence':occurrence.pk,'action':'complete'})
        response=self.client.get(reverse('home'))
        self.assertEqual(response.context['done_count'],1)
        self.assertNotContains(response,'Wash dishes')

    def test_yesterday_and_tomorrow_cannot_be_changed_from_home(self):
        for day in [-1,1]:
            occurrence=self.occurrence(f'Not today {day}',day=day)
            self.assertEqual(self.client.post(reverse('home'),{'occurrence':occurrence.pk,'action':'complete'}).status_code,403)

    def test_today_calendar_includes_quiet_guests_and_cross_day_events(self):
        from households.models import HouseEvent
        for kind in ['quiet','guests','other']:
            HouseEvent.objects.create(workspace=self.home,title=f'Today {kind}',kind=kind,starts_at=self.start,ends_at=self.start+timedelta(hours=2))
        HouseEvent.objects.create(workspace=self.home,title='Overnight stay',kind='guests',starts_at=self.start-timedelta(days=1),ends_at=self.start+timedelta(hours=1))
        HouseEvent.objects.create(workspace=self.home,title='Tomorrow event',kind='quiet',starts_at=self.start+timedelta(days=1),ends_at=self.start+timedelta(days=1,hours=1))
        response=self.client.get(reverse('home'))
        for title in ['Today quiet','Today guests','Today other','Overnight stay']:
            self.assertContains(response,title)
        self.assertNotContains(response,'Tomorrow event')

    def test_bill_due_today_only_for_payer_or_participant(self):
        from expenses.models import RecurringBill
        other_user=get_user_model().objects.create_user(username='bill-roommate')
        other=Membership.objects.create(workspace=self.home,user=other_user,display_name='Other')
        def bill(title,day=0,active=True):
            return RecurringBill.objects.create(workspace=self.home,title=title,amount_cents=240000,paid_by=other,created_by=other,next_due=household_today(self.home)+timedelta(days=day),active=active)
        rent=bill('Rent due');rent.participants.add(self.member)
        bill('Not my bill')
        tomorrow=bill('Tomorrow bill',1);tomorrow.participants.add(self.member)
        inactive=bill('Inactive bill',active=False);inactive.participants.add(self.member)
        response=self.client.get(reverse('home'))
        self.assertContains(response,'Rent due')
        self.assertContains(response,'Full bill $2400.00')
        for title in ['Not my bill','Tomorrow bill','Inactive bill']:
            self.assertNotContains(response,title)
