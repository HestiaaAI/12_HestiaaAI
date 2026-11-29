from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from .models import Membership, Workspace

class HouseCalendarTests(TestCase):
    def setUp(self):
        self.home=Workspace.objects.create(name='Home')
        self.user=get_user_model().objects.create_user(username='calendar-member')
        self.member=Membership.objects.create(workspace=self.home,user=self.user,display_name='Member')
        self.other=get_user_model().objects.create_user(username='calendar-other')
        self.roommate=Membership.objects.create(workspace=self.home,user=self.other,display_name='Other')
        self.client.force_login(self.user)
        self.url=reverse('households:calendar')
        self.data={'title':'Guests for the weekend','kind':'guests','starts_at':'2026-11-13T18:00','ends_at':'2026-11-15T10:00','location':'Guest room','notes':'Two guests'}
    def create(self):
        self.assertEqual(self.client.post(self.url,self.data).status_code,302)
        from .models import HouseEvent
        return HouseEvent.objects.get()
    def test_create_and_month_display(self):
        event=self.create()
        self.assertEqual(event.workspace,self.home)
        self.assertEqual(event.created_by,self.member)
        self.assertContains(self.client.get(self.url,{'month':'2026-11'}),'Guests for the weekend')
        self.assertNotContains(self.client.get(self.url,{'month':'2026-12'}),'Guests for the weekend')
    def test_invalid_range_is_rejected(self):
        self.data['ends_at']='2026-11-12T10:00'
        self.assertEqual(self.client.post(self.url,self.data).status_code,200)
        from .models import HouseEvent
        self.assertFalse(HouseEvent.objects.exists())
    def test_other_member_cannot_edit_but_owner_can(self):
        event=self.create();url=reverse('households:calendar-edit',args=[event.pk])
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url,self.data).status_code,403)
        self.roommate.role='OWNER';self.roommate.save()
        self.assertEqual(self.client.post(url,{**self.data,'title':'Updated guests'}).status_code,302)
    def test_outside_household_cannot_access_event(self):
        event=self.create();outside=Workspace.objects.create(name='Outside')
        self.member.workspace=outside;self.member.save()
        self.assertEqual(self.client.get(reverse('households:calendar-edit',args=[event.pk])).status_code,404)
        self.assertNotContains(self.client.get(self.url,{'month':'2026-11'}),'Guests for the weekend')
    def test_delete_requires_confirmation(self):
        event=self.create();url=reverse('households:calendar-edit',args=[event.pk])
        self.client.post(url,{'action':'delete'})
        event.refresh_from_db()
        self.assertEqual(self.client.post(url,{'action':'delete','confirm':'yes'}).status_code,302)
        from .models import HouseEvent
        self.assertFalse(HouseEvent.objects.exists())
