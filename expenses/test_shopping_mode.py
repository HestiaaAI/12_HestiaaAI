from django.test import TestCase
from django.urls import reverse
from expenses import test_visibility_flow as fixtures
from expenses.purchases import create_item, check_item
from expenses.shopping_sections import department
from expenses.models import PurchaseList


class ShoppingModeTests(TestCase):
    setUp = fixtures.VisibilityFlowTests.setUp
    create_list = fixtures.VisibilityFlowTests.create_list

    def test_sections_and_cart_keep_quantities_and_exclude_completed(self):
        bananas = create_item(self.a, 'Bananas', 2, 'household')
        soap = create_item(self.a, 'Dish soap', 1, 'personal')
        check_item(self.a, soap.pk, True)
        response = self.clients[self.a.pk].get(reverse('groceries:shopping', args=[self.home.pk]), {'mode': 'shop'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['remaining'], 1)
        self.assertEqual(response.context['departments'][0]['title'], 'Produce')
        self.assertEqual(response.context['departments'][0]['rows'][0]['total_units'], 2)
        self.assertEqual(response.context['cart'][0]['item'].pk, soap.pk)
        self.assertEqual(department('Frozen peas'), 'frozen')
        self.assertEqual(department('Dish soap'), 'cleaning')
        self.assertEqual(department('Oat milk'), 'dairy')
        self.assertEqual(department('Avocado oil'), 'pantry')

    def test_excluded_roommate_cannot_select_private_trip_list(self):
        self.clients[self.a.pk].post(reverse('groceries:list-create', args=[self.home.pk]),
            {'title': 'Surprise birthday', 'visibility': 'SELECTED', 'readers': [self.b.pk], 'confirm': 'on'})
        private = PurchaseList.objects.get(title='Surprise birthday')
        create_item(self.a, 'Secret cake', 1, 'household', purchase_list=private)
        url = reverse('groceries:shopping', args=[self.home.pk])
        response = self.clients[self.owner.pk].get(url, {'mode': 'shop'})
        self.assertNotContains(response, 'Surprise birthday')
        self.assertNotContains(response, 'Secret cake')
        self.assertEqual(self.clients[self.owner.pk].get(url, {'mode': 'shop', 'lists': private.pk}).status_code, 404)
        response = self.clients[self.b.pk].get(url, {'mode': 'shop', 'lists': private.pk})
        self.assertContains(response, 'Secret cake')
