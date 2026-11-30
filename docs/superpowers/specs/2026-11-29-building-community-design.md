# Building Community Design

## Product boundary

Hestia Community connects independent household workspaces inside one managed building. Household tasks, expenses, groceries, receipts, AI inputs, and member details remain private. Residents deliberately publish only the text they place in a community post.

## Trust and access

- Only a Django staff user can create the first building community and assign its property manager.
- The manager creates apartment-specific invite codes. Raw codes are displayed once and only their SHA-256 digests are stored.
- A current household owner can connect their selected household with an unused code.
- Joining one apartment grants community access to all active members of that Hestia household.
- The manager can deactivate a connected apartment after move-out. A household owner can also leave.
- An address, building name, or guessed apartment number never grants access.

## Community experience

The resident page resembles a warm building noticeboard. It shows open cards for offers, requests, and gatherings. A resident can post extra ingredients, ask a neighbor for something, or organize a shared meal. Neighbors can respond as interested, joining, or bringing something. Authors can close their own posts.

The manager page resembles a small lobby desk. It shows connected apartments, creates one-time apartment passes, and allows access to be withdrawn.

## Data model

- `BuildingCommunity`: name, address label, assigned manager, active state.
- `ApartmentInvite`: building, apartment label, digest-only code, expiry, claim state.
- `CommunityHousehold`: one active household-to-building connection and apartment label.
- `CommunityPost`: explicitly published content with type, optional gathering time/location, and open/closed state.
- `PostParticipation`: one resident response per post with an optional contribution.

Cross-household records use household and membership identifiers only for authorization and attribution. They never point at private grocery, inventory, task, receipt, or expense records.

## Interface

Add a Community destination to the signed-in navigation. Residents without access see a friendly apartment-pass screen. Connected residents see building windows, a community pulse summary, quick post actions, and colorful post cards. Managers get a separate access desk. Layouts remain responsive and follow Hestia's cream, sage, peach, rounded-card visual language.

## Acceptance checks

- Outsiders cannot read posts, respond, or join using an address.
- Non-owners cannot attach a household.
- Codes are single-use, expiring, and not stored raw.
- A resident sees only the community connected to the currently selected household.
- Managers control only communities assigned to them; staff retains bootstrap access.
- Posts reveal only explicitly entered post fields.
