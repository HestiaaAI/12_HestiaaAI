from datetime import timedelta
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from .models import Workspace, Membership, HouseRule, RuleAcknowledgment, HouseStatus, HouseEvent, GuestConcern, HouseHelpOffer


class HouseLifeTests(TestCase):
    def setUp(self):
        self.home=Workspace.objects.create(name='Home')
        self.a,self.b,self.c=[Membership.objects.create(workspace=self.home,display_name=n,user=get_user_model().objects.create_user(username=n),role='OWNER' if n=='A' else 'ADULT') for n in ['A','B','C']]
        self.clients={m.pk:Client() for m in [self.a,self.b,self.c]}
        for m in [self.a,self.b,self.c]:self.clients[m.pk].force_login(m.user)
        self.url=reverse('households:life')
    def post(self,m,data):return self.clients[m.pk].post(self.url,data)
    def test_rule_versions_require_fresh_acknowledgment(self):
        self.post(self.a,{'action':'rule','title':'Quiet nights','body':'Quiet after 10pm','version':0})
        rule=HouseRule.objects.get()
        self.post(self.b,{'action':'ack','rule':rule.pk,'version':1})
        self.assertEqual(RuleAcknowledgment.objects.get().version,1)
        self.post(self.b,{'action':'rule','rule':rule.pk,'version':1,'title':'No','body':'No'})
        rule.refresh_from_db();self.assertEqual(rule.version,1)
        self.post(self.a,{'action':'rule','rule':rule.pk,'version':1,'title':'Quiet nights','body':'Quiet after 11pm'})
        self.post(self.b,{'action':'ack','rule':rule.pk,'version':1})
        self.assertContains(self.clients[self.b.pk].get(self.url),'Acknowledge version 2')
    def test_status_is_audience_limited_and_expires(self):
        self.post(self.a,{'action':'status','message':'Exam tomorrow: calculus final','visibility':'SELECTED','readers':[self.b.pk],'hours':24})
        self.assertEqual(list(self.clients[self.b.pk].get(self.url).context['statuses'].values_list('message',flat=True)),['Exam tomorrow: calculus final'])
        self.assertFalse(self.clients[self.c.pk].get(self.url).context['statuses'].exists())
        HouseStatus.objects.update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertFalse(self.clients[self.b.pk].get(self.url).context['statuses'].exists())
    def test_guest_concern_private_to_author_and_host_even_for_owner(self):
        event=HouseEvent.objects.create(workspace=self.home,created_by=self.b,title='Guest night',kind='guests',starts_at=timezone.now(),ends_at=timezone.now()+timedelta(hours=6))
        self.post(self.c,{'action':'concern','event':event.pk,'message':'Private concern example'})
        self.assertEqual(GuestConcern.objects.count(),1)
        self.assertContains(self.clients[self.b.pk].get(self.url),'Private concern example')
        self.assertNotContains(self.clients[self.a.pk].get(self.url),'Private concern example')
        self.post(self.c,{'action':'offer','event':event.pk,'recipient':self.b.pk,'message':'I can clean the kitchen'})
        offer=HouseHelpOffer.objects.get();self.assertEqual(offer.state,'pending')
        self.post(self.a,{'action':'respond','offer':offer.pk,'decision':'accepted'})
        offer.refresh_from_db();self.assertEqual(offer.state,'pending')
        self.post(self.b,{'action':'respond','offer':offer.pk,'decision':'accepted'})
        offer.refresh_from_db();self.assertEqual(offer.state,'accepted')
    def test_foreign_household_and_removed_member_rejected(self):
        other=Workspace.objects.create(name='Other');rule=HouseRule.objects.create(workspace=other,title='Hidden',body='Hidden')
        self.post(self.a,{'action':'ack','rule':rule.pk,'version':1})
        self.assertFalse(RuleAcknowledgment.objects.exists())
        self.a.is_active=False;self.a.save()
        self.assertEqual(self.post(self.a,{'action':'status','message':'Hidden','visibility':'HOUSEHOLD','hours':24}).status_code,302)
        self.assertFalse(HouseStatus.objects.exists())

    def test_chore_cover_requires_current_assignee_acceptance(self):
        from workflows.models import Task, TaskOccurrence
        from workflows.task_workflow import assign_occurrence, active_assignment
        task=Task.objects.create(workspace=self.home,title='Wash dishes')
        occurrence=TaskOccurrence.objects.create(task=task)
        assign_occurrence(occurrence,assignee=self.b,proposed_by=self.a)
        self.post(self.a,{'action':'offer','occurrence':occurrence.pk,'recipient':self.b.pk,'message':'I can cover dishes'})
        offer=HouseHelpOffer.objects.get()
        self.assertEqual(active_assignment(occurrence).offered_to_membership_id,self.b.pk)
        self.post(self.c,{'action':'respond','offer':offer.pk,'decision':'accepted'})
        self.assertEqual(active_assignment(occurrence).offered_to_membership_id,self.b.pk)
        self.post(self.b,{'action':'respond','offer':offer.pk,'decision':'accepted'})
        self.assertEqual(active_assignment(occurrence).offered_to_membership_id,self.a.pk)
        self.post(self.b,{'action':'respond','offer':offer.pk,'decision':'accepted'})
        self.assertEqual(occurrence.assignments.count(),2)

    def test_stale_chore_offer_cannot_reassign_another_roommate(self):
        from workflows.models import Task, TaskOccurrence
        from workflows.task_workflow import assign_occurrence, active_assignment
        task=Task.objects.create(workspace=self.home,title='Vacuum')
        occurrence=TaskOccurrence.objects.create(task=task)
        assign_occurrence(occurrence,assignee=self.b,proposed_by=self.a)
        self.post(self.a,{'action':'offer','occurrence':occurrence.pk,'recipient':self.b.pk,'message':'Cover this'})
        offer=HouseHelpOffer.objects.get()
        assign_occurrence(occurrence,assignee=self.c,proposed_by=self.a)
        self.post(self.b,{'action':'respond','offer':offer.pk,'decision':'accepted'})
        self.assertEqual(active_assignment(occurrence).offered_to_membership_id,self.c.pk)
        offer.refresh_from_db();self.assertEqual(offer.state,'pending')

    def test_house_life_focuses_on_calendar_and_rules(self):
        response=self.clients[self.a.pk].get(self.url)
        self.assertContains(response,'Our house, our agreements.')
        self.assertContains(response,'Full calendar')
        self.assertNotContains(response,'How’s your week looking?')
        self.assertNotContains(response,'Helping hands')
