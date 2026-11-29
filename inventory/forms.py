from decimal import Decimal

from django import forms

from inventory.models import GroceryBatch
from inventory.receipt import MAX_RECEIPT_ROWS


class ConsumeStockForm(forms.Form):
    batch = forms.IntegerField(required=False, min_value=1)
    quantity = forms.DecimalField(min_value=Decimal("0.001"), max_digits=16, decimal_places=3)
    revision = forms.CharField(max_length=64)


class GroceryBatchForm(forms.ModelForm):
    class Meta:
        model = GroceryBatch
        fields = ("name", "quantity", "unit", "storage", "expires_on")
        labels = {"expires_on": "Use by"}
        widgets = {"expires_on": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.expires_on:
            source = self.instance.get_use_by_source_display().lower()
            self.fields["expires_on"].help_text = f"Saved date ({source}). Changing it records an entered date."

    def save(self, commit=True):
        batch = super().save(commit=False)
        if not batch.expires_on:
            batch.use_by_source = GroceryBatch.DateSource.UNKNOWN
        elif "expires_on" in self.changed_data or batch._state.adding:
            batch.use_by_source = GroceryBatch.DateSource.ENTERED
        if commit:
            batch.save()
        return batch


class ReceiptBatchForm(GroceryBatchForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["storage"].choices = [("", "Choose storage"), *GroceryBatch.Storage.choices]
        self.initial.setdefault("storage", "")
        if self.initial.get("expires_on"):
            self.fields["expires_on"].help_text = "Estimated use-by date. Check the package and edit or clear the estimate."

    def save(self, commit=True):
        batch = super().save(commit=False)
        if batch.expires_on and batch.expires_on == self.initial.get("expires_on"):
            batch.use_by_source = GroceryBatch.DateSource.ESTIMATED
        if commit:
            batch.save()
        return batch


class ReceiptReviewFormSet(forms.BaseFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["DELETE"].label = "Skip this item"


ReceiptBatchFormSet = forms.formset_factory(
    ReceiptBatchForm, formset=ReceiptReviewFormSet, extra=0, can_delete=True, min_num=1, validate_min=True,
    max_num=MAX_RECEIPT_ROWS, validate_max=True, absolute_max=MAX_RECEIPT_ROWS,
)
