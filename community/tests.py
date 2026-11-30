import hashlib
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from households.models import Membership, Workspace

from .models import ApartmentInvite, BuildingCommunity, CommunityChatMessage, CommunityHousehold, CommunityPost, PostParticipation
from .services import CommunityError, claim_apartment_pass, create_apartment_pass, create_post, respond_to_post


class CommunityServiceTests(TestCase):
    def setUp(self):
        users = [get_user_model().objects.create_user(username=name) for name in ("manager", "owner", "roommate", "neighbor", "outsider")]
        self.manager, self.owner_user, self.roommate_user, self.neighbor_user, self.outsider = users
        self.home = Workspace.objects.create(name="Apartment 3A")
        self.owner = Membership.objects.create(workspace=self.home, user=self.owner_user, display_name="Owner", role=Membership.MemberRole.OWNER)
        self.roommate = Membership.objects.create(workspace=self.home, user=self.roommate_user, display_name="Roommate")
        self.neighbor_home = Workspace.objects.create(name="Apartment 4B")
        self.neighbor = Membership.objects.create(workspace=self.neighbor_home, user=self.neighbor_user, display_name="Neighbor", role=Membership.MemberRole.OWNER)
        self.building = BuildingCommunity.objects.create(name="Juniper Court", address_label="1200 Green Street", manager=self.manager)

    def test_pass_is_digest_only_and_single_use(self):
        invitation, raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label="3A")
        self.assertEqual(invitation.token_digest, hashlib.sha256(raw.encode()).hexdigest())
        self.assertNotIn(raw, invitation.token_digest)
        link = claim_apartment_pass(actor=self.owner, raw_token=raw)
        self.assertEqual(link.workspace, self.home)
        with self.assertRaisesMessage(CommunityError, "already been used"):
            claim_apartment_pass(actor=self.neighbor, raw_token=raw)

    def test_only_owner_can_connect_household(self):
        _, raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label="3A")
        with self.assertRaises(PermissionDenied):
            claim_apartment_pass(actor=self.roommate, raw_token=raw)

    def test_only_assigned_manager_can_create_pass(self):
        with self.assertRaises(PermissionDenied):
            create_apartment_pass(actor=self.outsider, community=self.building, apartment_label="3A")

    def test_posts_and_responses_require_active_building_membership(self):
        self.join(self.owner, "3A")
        post = create_post(actor=self.roommate, kind="OFFER", title="Extra rice", body="Enough for four bowls")
        self.assertEqual(post.community, self.building)
        with self.assertRaises(PermissionDenied):
            respond_to_post(actor=self.neighbor, post=post, response="INTERESTED")
        self.join(self.neighbor, "4B")
        response = respond_to_post(actor=self.neighbor, post=post, response="INTERESTED", contribution="Two, please")
        self.assertEqual(response.contribution, "Two, please")
        self.assertEqual(PostParticipation.objects.filter(post=post).count(), 1)

    def test_each_post_kind_accepts_only_relevant_responses(self):
        self.join(self.owner, "3A")
        self.join(self.neighbor, "4B")
        offer = create_post(actor=self.owner, kind="OFFER", title="Extra lemons", body="Take a few")
        request = create_post(actor=self.owner, kind="REQUEST", title="Need sugar", body="One cup")
        gathering = create_post(
            actor=self.owner, kind="GATHERING", title="Rice night", body="Join us",
            event_at=timezone.now() + timedelta(days=1), location="Common room",
        )

        with self.assertRaisesMessage(ValidationError, "does not fit this post"):
            respond_to_post(actor=self.neighbor, post=offer, response="BRINGING")
        with self.assertRaisesMessage(ValidationError, "does not fit this post"):
            respond_to_post(actor=self.neighbor, post=request, response="JOINING")
        with self.assertRaisesMessage(ValidationError, "does not fit this post"):
            respond_to_post(actor=self.neighbor, post=gathering, response="INTERESTED")

    def test_request_moves_to_done_when_neighbor_is_bringing_it(self):
        self.join(self.owner, "3A")
        self.join(self.neighbor, "4B")
        post = create_post(actor=self.owner, kind="REQUEST", title="Need sugar", body="One cup for baking")
        respond_to_post(actor=self.neighbor, post=post, response="BRINGING", contribution="Sugar")
        post.refresh_from_db()
        self.assertEqual(post.status, CommunityPost.Status.CLOSED)

    def test_gathering_requires_a_date_and_location(self):
        self.join(self.owner, "3A")
        with self.assertRaises(ValidationError):
            create_post(actor=self.owner, kind="GATHERING", title="Rice night", body="Join us")

    def test_private_household_records_are_not_part_of_post_model(self):
        private_names = {"expense", "receipt", "inventory", "task"}
        field_names = {field.name for field in CommunityPost._meta.fields}
        self.assertTrue(private_names.isdisjoint(field_names))

    def test_household_can_rejoin_after_leaving(self):
        first = self.join(self.owner, "3A")
        first.is_active = False
        first.save(update_fields=("is_active",))
        second = self.join(self.owner, "3A")
        self.assertNotEqual(first.pk, second.pk)
        self.assertTrue(second.is_active)

    def test_second_pass_for_connected_apartment_fails_safely(self):
        _, first_raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label="3A")
        _, second_raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label="3A")
        claim_apartment_pass(actor=self.owner, raw_token=first_raw)
        with self.assertRaisesMessage(CommunityError, "already connected"):
            claim_apartment_pass(actor=self.neighbor, raw_token=second_raw)

    def join(self, actor, apartment):
        _, raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label=apartment)
        return claim_apartment_pass(actor=actor, raw_token=raw)


class CommunityViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(username="staff", is_staff=True)
        self.manager = User.objects.create_user(username="property-manager")
        self.owner_user = User.objects.create_user(username="resident-owner")
        self.neighbor_user = User.objects.create_user(username="neighbor-owner")
        self.home = Workspace.objects.create(name="Home 2A")
        self.owner = Membership.objects.create(workspace=self.home, user=self.owner_user, display_name="Avery", role=Membership.MemberRole.OWNER)
        self.neighbor_home = Workspace.objects.create(name="Home 2B")
        self.neighbor = Membership.objects.create(workspace=self.neighbor_home, user=self.neighbor_user, display_name="Noor", role=Membership.MemberRole.OWNER)
        self.building = BuildingCommunity.objects.create(name="Juniper Court", address_label="Green Street", manager=self.manager)

    def test_unconnected_resident_gets_pass_screen_not_feed(self):
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("community:home"))
        self.assertContains(response, "Enter your apartment pass")
        self.assertNotContains(response, "Neighbor noticeboard")

    def test_property_manager_without_household_reaches_access_desk(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("community:home"))
        self.assertRedirects(response, reverse("community:manage"))

    def test_owner_can_join_then_create_post(self):
        _, raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label="2A")
        self.client.force_login(self.owner_user)
        response = self.client.post(reverse("community:join"), {"apartment_pass": raw})
        self.assertRedirects(response, reverse("community:home"))
        response = self.client.post(reverse("community:new-post"), {
            "kind": "GATHERING", "title": "Rice night", "body": "Rice for six",
            "location": "Common room", "event_at": "2026-12-03T19:00",
        })
        self.assertRedirects(response, reverse("community:home"))
        response = self.client.get(reverse("community:home"))
        self.assertContains(response, "Rice night")
        self.assertContains(response, "Neighbor noticeboard")

    def test_event_room_shows_when_where_attendees_and_contributions(self):
        self.connect(self.owner, "2A")
        self.connect(self.neighbor, "2B")
        event_at = timezone.now() + timedelta(days=2)
        post = create_post(
            actor=self.owner, kind="GATHERING", title="Rice night", body="Rice for six",
            event_at=event_at, location="Common room",
        )
        respond_to_post(actor=self.neighbor, post=post, response="BRINGING", contribution="Roasted vegetables")
        self.client.force_login(self.owner_user)
        feed_response = self.client.get(reverse("community:home"))
        self.assertContains(feed_response, "Rice night")
        self.assertNotContains(feed_response, "Roasted vegetables")
        response = self.client.get(reverse("community:event-room", args=[post.pk]))
        self.assertContains(response, "Rice night")
        self.assertContains(response, event_at.strftime("%b"))
        self.assertContains(response, "Hosted by Home 2A")
        self.assertContains(response, "Apartment 2A")
        self.assertContains(response, "Noor")
        self.assertContains(response, "Roasted vegetables")

    def test_event_chat_is_live_json_and_building_private(self):
        self.connect(self.owner, "2A")
        self.connect(self.neighbor, "2B")
        post = create_post(
            actor=self.owner, kind="GATHERING", title="Potluck", body="Bring a plate",
            event_at=timezone.now() + timedelta(days=1), location="Courtyard",
        )
        self.client.force_login(self.neighbor_user)
        response = self.client.post(reverse("community:event-chat-send", args=[post.pk]), {"message": "I can bring salad"})
        self.assertRedirects(response, reverse("community:event-room", args=[post.pk]))
        message = CommunityChatMessage.objects.get(post=post)
        self.assertEqual(message.author, self.neighbor)
        response = self.client.get(reverse("community:event-chat", args=[post.pk]), {"after": 0})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["messages"][0]["message"], "I can bring salad")
        self.assertEqual(response.json()["messages"][0]["author"], "Noor")
        response = self.client.post(
            reverse("community:event-chat-send", args=[post.pk]),
            {"message": "Should I bring bowls too?"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["message"]["message"], "Should I bring bowls too?")
        self.assertTrue(response.json()["message"]["mine"])

    def test_other_building_posts_are_never_visible(self):
        self.connect(self.owner, "2A")
        other = BuildingCommunity.objects.create(name="Other Place", address_label="Elsewhere", manager=self.manager)
        CommunityHousehold.objects.create(community=other, workspace=self.neighbor_home, apartment_label="9Z", joined_by=self.neighbor)
        CommunityPost.objects.create(community=other, household=self.neighbor_home, author=self.neighbor, kind="OFFER", title="Secret tomatoes", body="Other building only")
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("community:home"))
        self.assertNotContains(response, "Secret tomatoes")

    def test_neighbor_can_respond_and_author_can_close(self):
        self.connect(self.owner, "2A")
        self.connect(self.neighbor, "2B")
        post = create_post(actor=self.owner, kind="OFFER", title="Extra rice", body="Two portions")
        self.client.force_login(self.neighbor_user)
        response = self.client.post(reverse("community:respond", args=[post.pk]), {"response": "INTERESTED", "contribution": "Two portions"})
        self.assertRedirects(response, reverse("community:home"))
        self.client.force_login(self.owner_user)
        response = self.client.post(reverse("community:close-post", args=[post.pk]))
        self.assertRedirects(response, reverse("community:home"))
        post.refresh_from_db()
        self.assertEqual(post.status, CommunityPost.Status.CLOSED)

    def test_feed_uses_different_response_language_for_each_post_type(self):
        self.connect(self.owner, "2A")
        create_post(actor=self.owner, kind="OFFER", title="Extra lemons", body="Take two")
        create_post(actor=self.owner, kind="REQUEST", title="Need sugar", body="One cup")
        create_post(
            actor=self.owner, kind="GATHERING", title="Rice night", body="Join us",
            event_at=timezone.now() + timedelta(days=1), location="Common room",
        )
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("community:home"))
        self.assertContains(response, "I’d like some")
        self.assertContains(response, "How much would you like")
        self.assertContains(response, "I can bring it")
        self.assertContains(response, "How can you help")
        self.assertContains(response, "I’m joining")
        self.assertContains(response, "What will you bring")

    def test_feed_separates_open_and_done_without_response_details(self):
        self.connect(self.owner, "2A")
        self.connect(self.neighbor, "2B")
        open_post = create_post(actor=self.owner, kind="OFFER", title="Extra lemons", body="Take two")
        done_post = create_post(actor=self.owner, kind="REQUEST", title="Need sugar", body="One cup")
        respond_to_post(actor=self.neighbor, post=done_post, response="BRINGING", contribution="Sugar")
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("community:home"))
        self.assertContains(response, "Still happening")
        self.assertContains(response, "Done")
        self.assertContains(response, open_post.title)
        self.assertContains(response, done_post.title)
        self.assertNotContains(response, "Noor · Bringing something")

    def test_staff_bootstraps_building_and_manager_issues_pass(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse("community:create-building"), {
            "name": "Maple House", "address_label": "Private address", "manager_username": self.manager.username,
        })
        self.assertRedirects(response, reverse("community:manage"))
        self.client.force_login(self.manager)
        response = self.client.post(reverse("community:new-pass"), {"community_id": self.building.pk, "apartment_label": "7C"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Copy this pass now")

    def connect(self, actor, apartment):
        _, raw = create_apartment_pass(actor=self.manager, community=self.building, apartment_label=apartment)
        return claim_apartment_pass(actor=actor, raw_token=raw)
