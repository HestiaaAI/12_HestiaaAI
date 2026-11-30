import hashlib

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse

from households.models import Membership, Workspace

from .models import ApartmentInvite, BuildingCommunity, CommunityHousehold, CommunityPost, PostParticipation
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
        response = respond_to_post(actor=self.neighbor, post=post, response="BRINGING", contribution="Vegetables")
        self.assertEqual(response.contribution, "Vegetables")
        self.assertEqual(PostParticipation.objects.filter(post=post).count(), 1)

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
            "location": "Common room",
        })
        self.assertRedirects(response, reverse("community:home"))
        response = self.client.get(reverse("community:home"))
        self.assertContains(response, "Rice night")
        self.assertContains(response, "Neighbor noticeboard")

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
        response = self.client.post(reverse("community:respond", args=[post.pk]), {"response": "BRINGING", "contribution": "Dal"})
        self.assertRedirects(response, reverse("community:home"))
        self.client.force_login(self.owner_user)
        response = self.client.post(reverse("community:close-post", args=[post.pk]))
        self.assertRedirects(response, reverse("community:home"))
        post.refresh_from_db()
        self.assertEqual(post.status, CommunityPost.Status.CLOSED)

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
