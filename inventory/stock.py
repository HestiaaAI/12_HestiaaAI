from dataclasses import dataclass, field

from django.utils import timezone
from django.utils.crypto import salted_hmac

from inventory.models import GroceryBatch


def batch_key(batch):
    return (" ".join(batch.name.split()).casefold(), batch.unit.strip().casefold(), batch.storage)


@dataclass
class StockGroup:
    batches: list[GroceryBatch] = field(default_factory=list)

    @property
    def first(self):
        return self.batches[0]

    @property
    def quantity(self):
        return sum(batch.quantity for batch in self.batches)

    @property
    def revision(self):
        snapshot = [(b.pk, str(b.quantity), b.expires_on, batch_key(b)) for b in self.batches]
        return salted_hmac("inventory.consume", repr(snapshot), algorithm="sha256").hexdigest()


def group_stock(batches):
    groups = {}
    for batch in sorted(batches, key=lambda b: (b.expires_on is None, b.expires_on, b.created_at, b.pk)):
        groups.setdefault(batch_key(batch), StockGroup()).batches.append(batch)
    return [groups[key] for key in sorted(groups)]


def consume_stock(group, quantity):
    """Deduct from an authorized group while the workspace is locked."""
    closed_at = timezone.now()
    for batch in group.batches:
        if quantity >= batch.quantity:
            quantity -= batch.quantity
            batch.state = GroceryBatch.State.CONSUMED
            batch.closed_at = closed_at
            batch.save(update_fields=["state", "closed_at"])
        else:
            batch.quantity -= quantity
            batch.save(update_fields=["quantity"])
            break
        if not quantity:
            break


def save_reviewed_stock(workspace, forms):
    """Create new batches from validated stock forms in the caller's transaction.

    The caller authorizes shared stock, locks the workspace, and owns replay
    protection. Restricted receipt lines must be excluded before calling.
    """
    batches = []
    for form in forms:
        if form.cleaned_data.get("DELETE"):
            continue
        batch = form.save(commit=False)
        batch.workspace = workspace
        batches.append(batch)
    return GroceryBatch.objects.bulk_create(batches)
