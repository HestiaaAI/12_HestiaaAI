# Scan & Split stock integration

Groceries opens the combined receipt review through **Scan receipt**. The
receipt upload also links to **Add stock without splitting costs**. In the
combined review, checking an item in **Add to shared groceries** opts that
line into stock. Saving confirms expenses and the selected batches together.

The inventory work starts from visibility foundation commit `dbf9cae`.
Grocery batches remain separate records. The inventory migration adds date
provenance and a record of completed stock-only reviews, without rewriting
existing dates. Existing dates have unknown provenance.

Use the expense draft's parsed lines and stable line IDs to prepare stock
suggestions. Pass each line's name and the receipt purchase date to
`inventory.receipt.stock_suggestion` for a proposed storage location and
use-by date. Keep quantity and unit from the shared parse. Use
`inventory.forms.ReceiptBatchForm` with the original estimate in server-owned
initial data and bind the approved stock values. The form records a retained
suggestion as estimated, a changed date as entered, and a cleared date as
unknown.

During confirmation, acquire the existing workspace lock, recheck membership
and draft audiences, and validate the stock forms for the selected lines.
Resolve stock eligibility from each line's final destination on the server.
Shared stock is household-visible, so restricted receipt lines must stay out
of it. Call `inventory.stock.save_reviewed_stock` inside the same transaction
as expense posting and the draft's completion record. Use the unified draft's
replay protection for both outcomes. The stock service appends new batches and
expects the caller to supply only validated, authorized forms.

The stock-only route continues to use its own review and confirmation record.
Its draft is signed, tied to the selected household and member, and valid for
24 hours. Repeating the same confirmation cannot add batches again. A new
stock-only scan starts a new review.

For joint release verification, cover expense-only, stock-only, and combined
saves, including mixed selections on one receipt. A failed stock write should
roll back expenses and the completion record. Repeated or concurrent
confirmation should create one result, and an audience change should require a
fresh review. Verify that restricted lines are absent from shared stock, Today,
and meal suggestions.
