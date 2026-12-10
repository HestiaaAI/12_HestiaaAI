# House Calendar Recurring Bills Design

## Goal

Show household recurring bills alongside house events in the shared House calendar, with a clear path to add and manage rent, electricity, water, subscriptions, and custom bills.

## Product behavior

- The House calendar shows every active recurring-bill occurrence in the selected month.
- Bill chips are visually distinct from guest, gathering, quiet-time, maintenance, and away events.
- Each chip shows the bill emoji, title, and expected amount.
- A recurring-bills section beneath the month summarizes upcoming bills and links to the existing bill details and recording flow.
- A prominent “Add recurring bill” action opens the existing recurring-bill editor in Expenses.
- Scheduled bills remain plans. Merely opening the calendar or adding a recurring bill never creates an expense.
- Recording the actual bill remains an explicit action in Expenses and preserves its existing idempotency and split rules.

## Architecture

`expenses.models.RecurringBill` remains the only bill source of truth. `expenses.bill_calendar.month_calendar` remains the recurrence calculator. The household calendar view reads the selected household’s active bills, asks that calculator for the selected month, and attaches projected bill occurrences to calendar cells without creating or updating data.

The shared calendar template adds bill chips, a bill legend, a bill-focused agenda section, and links to the existing `expenses:recurring` route. No new models, migrations, duplicate forms, reminders, or accounting paths are introduced.

## Authorization and privacy

- The view continues to use `require_household(request)` and reads only `actor.workspace.recurring_bills`.
- Bill links include the selected workspace ID and therefore pass through the existing expense membership check.
- No bill data from another household is queried or rendered.
- Calendar GET requests remain read-only and do not collect reminders or create expenses.

## Visual direction

Bills appear as compact warm-gold chips within the existing creative house-diary calendar. The legend uses familiar emojis such as 🏠, ⚡, 💧, 🌐, and 📺. The bill agenda is a consistent card grid with a clear “planned, not charged” note.

## Verification

Tests cover monthly projection, household isolation, inactive bills, links to bill management, and the guarantee that viewing the calendar creates no expense or recurring-bill entry.
