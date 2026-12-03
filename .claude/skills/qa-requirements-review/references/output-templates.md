# Output templates (load before writing any output file)

All files are English (rule 47), live in the run folder and are read by the superagent and the Planner.
Neutral example: app "Shop", ticket SHOP-12.

## requirements-digest.md

```markdown
# Requirements digest: SHOP-12 Discount code at checkout

## Sources
| Source | Place in hierarchy | Status | Note |
| --- | --- | --- | --- |
| source/ticket.md | 1 ticket and AC | read | 4 AC, 6 comments (2 after last AC change) |
| docs/source/checkout-spec.md | 2 specification | read | pages 3-5 |
| Figma frames | 3 design | missing | limitation: no export for the cart screen |

## Summary
Three to five sentences: what changes, for whom, on which platforms.

## Screens and flows in scope
- Cart: apply code, remove code, error states.

## Acceptance criteria
| ID | Given/When/Then | Quote + location | Status |
| --- | --- | --- | --- |
| SHOP-12-AC1 | Given a cart with one item When the customer applies a valid code Then the total drops by the code percentage | "A valid code reduces the total" (source/ticket.md, AC) | accepted |

## Decisions from comments
| Comment | Author, date | Decision | After last AC change | Resolves this topic |

## Current behaviour from code
| Behaviour | Code reference | Matches AC |
| Code length limited to 12 characters | lib/cart/discount_field.dart:42@<commit> (DiscountField) | not in AC: gap R4 |

## Design states
One checklist table per screen (references/checklists.md, section 3).

## Labels, components, linked issues, attachments

## Findings not in the table

## Limitations
```

## requirements-changes.md

```markdown
# Proposed registry changes: SHOP-12
Accepted by the tester with the plan (gate 4) or after the review; written only by `python3 qa.py state`.

| ID | Change | Given/When/Then | Source | Approved by | Status | Question |
| --- | --- | --- | --- | --- | --- | --- |
| SHOP-12-AC2 | outdated | ... | "Discount applies to the whole cart" (source/ticket.md, AC) | Product owner, ticket link | outdated, superseded by SHOP-12-AC5 | |
| SHOP-12-AC5 | new | Given a cart with a gift card When ... Then the discount skips the gift card | "Discount excludes gift cards" (source/ticket.md, C3) | none | ASSUMPTION | To the AC author: update AC2 as in C3? (yes/no) |
```

## proposals/requirements-SHOP-12.json

```json
{
  "schema_version": 1,
  "kind": "requirements",
  "role": "requirements",
  "created_at": "2026-11-26T10:00:00Z",
  "summary": "SHOP-12: 3 AC accepted, AC2 outdated by C3, 1 ASSUMPTION",
  "payload": {
    "schema_version": 1,
    "source_key": "SHOP-12",
    "source_type": "ticket",
    "requirements": [
      {"id": "SHOP-12-AC1", "version": 1,
       "text": "Given a cart with one item When the customer applies a valid 10% code Then the total drops by 10%",
       "source": {"quote": "A valid code reduces the total", "location": "source/ticket.md, AC"},
       "approved_by": {"person": "Product owner (process map)", "link": "https://shop.atlassian.net/browse/SHOP-12"},
       "status": "accepted",
       "computed_values": {"total": {"expression": "round_money(price * qty * (1 - discount_pct / 100))",
                                     "inputs": {"price": "9.99", "qty": 3, "discount_pct": 10}, "unit": "EUR"}},
       "updated_at": "2026-11-26"},
      {"id": "SHOP-12-AC2", "version": 1,
       "text": "Given a cart with a gift card When the customer applies a valid code Then the discount applies to the whole cart",
       "source": {"quote": "Discount applies to the whole cart", "location": "source/ticket.md, AC"},
       "approved_by": {"person": "Product owner (process map)", "link": "https://shop.atlassian.net/browse/SHOP-12"},
       "status": "outdated", "superseded_by": "SHOP-12-AC5", "updated_at": "2026-11-26"},
      {"id": "SHOP-12-AC5", "version": 1,
       "text": "Given a cart with a gift card When the customer applies a valid code Then the discount skips the gift card",
       "source": {"quote": "Discount excludes gift cards", "location": "source/ticket.md, C3",
                  "author": "Product owner", "date": "2026-11-18"},
       "approved_by": null,
       "status": "ASSUMPTION",
       "question": {"text": "Should SHOP-12-AC2 be updated to exclude gift cards, as decided in C3? (yes/no)",
                    "addressee": "AC author (product owner)"},
       "updated_at": "2026-11-26"},
      {"id": "SHOP-12-AC4", "version": 1,
       "text": "Given the code field on the cart When the customer uses it Then it works like the checkout code field",
       "source": {"quote": "The cart code field works like the checkout one", "location": "source/ticket.md, AC"},
       "approved_by": {"person": "Product owner (process map)", "link": "https://shop.atlassian.net/browse/SHOP-12"},
       "status": "accepted", "updated_at": "2026-11-26"},
      {"id": "SHOP-12-AC6", "version": 1,
       "text": "Given the code field on the cart When the discount request fails Then the field keeps the code and shows 'Try again', as the checkout code field does",
       "source": {"quote": "The cart code field works like the checkout one", "location": "source/ticket.md, AC"},
       "approved_by": {"person": "Product owner (process map)", "link": "https://shop.atlassian.net/browse/SHOP-12"},
       "status": "accepted",
       "reference": {"requirement": "SHOP-12-AC4",
                     "code": ["lib/checkout/code_field.dart:88@4f2a91c (CodeField._onError)"]},
       "updated_at": "2026-11-26"}
    ]
  }
}
```

Rules the payload must meet (the merge refuses it otherwise): ticket IDs are `<KEY>-AC<n>`, document IDs
`<DOC>-R<n>`; `text` reads Given ... When ... Then; `accepted` needs `approved_by` with person and link;
`outdated` needs `superseded_by`; `ASSUMPTION` needs `question` with text and addressee; no duplicate IDs; a
`reference` names an accepted requirement (here AC4, "works like the checkout one") and code citations that resolve
at the commit in `app-code.json` (rule 58, reference behaviour: a derived requirement, no question).
Existing IDs from `requirements/<KEY>.json` keep their ID; a changed text gets a status, never a new meaning
under the old ID.

## clarification-questions.md

```markdown
# Clarification questions: SHOP-12
Nothing here is sent; the tester decides what goes where (rule 11).

## To: Product owner (resolves requirements)
1. Should SHOP-12-AC2 be updated to exclude gift cards, as decided in C3? (yes/no)
   - From: review row R2
   - Depends on: SHOP-12-AC2; expected total in the gift-card cases
   - Unblocking answer: yes or no; until then the plan applies C3 as an ASSUMPTION

## To: Designer (resolves design)
1. Is there a frame for the cart in the no-network state? (yes, link / no, use the generic error screen)
```

Order addressees as in `docs/process-map.md`; at most one question per finding; reference the review row.
