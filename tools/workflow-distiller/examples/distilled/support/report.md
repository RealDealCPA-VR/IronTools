# Workflow Distiller report

Analysed **9 trace(s)** with **108 LLM call(s)** across **12 call-site(s)**. **10** call-site(s) can be replaced by verified deterministic code; **2** stay LLM calls.

Decision rule: accuracy ≥ 100% on every observed example, confidence ≥ 0.50, at least 2 examples (normalisation: `strip`).

## Savings (observed traffic)

| | LLM calls | Tokens in | Tokens out | Cost | LLM latency |
|---|---:|---:|---:|---:|---:|
| Before | 108 | 3,553 | 805 | $0.0474 | 47.9 s |
| After | 18 | 718 | 438 | $0.0436 | 19.5 s |
| **Saved** | **90 (83%)** | **2,835** | **367** | **$0.0037 (8%)** | **28.4 s** |

Projected saving: **$0.0346 per 1,000 workflow LLM calls** with the same call mix.

## Call-sites

| Site | Model | Calls | Decision | Method | Accuracy | Confidence | Saved |
|---|---|---:|---|---|---:|---:|---:|
| `extract_order_id_customer` | acme-small | 9 | ✅ replace | extract | 100% | 0.85 | $0.0004 |
| `order_record_compact_json` | acme-small | 9 | ✅ replace | json | 100% | 0.90 | $0.0010 |
| `classify_priority_support_ticket` | acme-small | 9 | ✅ replace | classify | 100% | 0.90 | $0.0003 |
| `which_team_owns_product` | acme-small | 9 | ✅ replace | lookup | 100% | 0.90 | $0.0002 |
| `select_language_ticket_all` | acme-small | 9 | ✅ replace | constant | 100% | 0.90 | $0.0003 |
| `normalise_sku_upper_case` | acme-small | 9 | ✅ replace | transform | 100% | 0.90 | $0.0001 |
| `convert_date_iso_format` | acme-small | 9 | ✅ replace | date | 100% | 0.90 | $0.0002 |
| `order_total_usd_refund` | acme-small | 9 | ✅ replace | arithmetic | 100% | 0.90 | $0.0003 |
| `clean_up_ticket_tags` | acme-small | 9 | ✅ replace | sort | 100% | 0.90 | $0.0004 |
| `write_email_subject_line` | acme-small | 9 | ✅ replace | fill | 100% | 0.81 | $0.0005 |
| `summarise_customer_s_issue` | acme-large | 9 | 🤖 keep LLM | - | - | - | $0.0000 |
| `write_short_empathetic_about` | acme-large | 9 | 🤖 keep LLM | - | - | - | $0.0000 |

## Replaced call-sites

### `extract_order_id_customer` (cs1)

- **Template:** `Extract the order ID from this customer message. Reply with the ID only.\n\nMessage: {message}order ORD-{ord}`
- **Slots:** `message`, `ord`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — extract: regex '([A-Z]+\\-\\d+)' on last line
- **Cost:** $0.0004 → $0.0000; tokens 386 → 0

| Candidate | Accuracy | Confidence |
|---|---:|---:|
| extract: regex '([A-Z]+\\-\\d+)' on last line | 100% | 0.85 |
| extract: regex 'order\\ ([A-Za-z0-9_\\-./@]+)' on last line | 100% | 0.85 |

<details><summary>Sample</summary>

```text
Extract the order ID from this customer message. Reply with the ID only.

Message: Hi, I was charged twice for order ORD-48213 and would like a refund for the duplicate payment.
---
ORD-48213
```

</details>

### `order_record_compact_json` (cs2)

- **Template:** `From this order record, return compact JSON with keys order, customer and total only.\n{total}`
- **Slots:** `total`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — json: project fields order<-id, customer<-customer.name, total<-total
- **Cost:** $0.0010 → $0.0000; tokens 676 → 0

<details><summary>Sample</summary>

```text
From this order record, return compact JSON with keys order, customer and total only.
{"id": "ORD-48213", "customer": {"name": "Dana Whitfield", "tier": "standard"}, "total": 150.0, "currency": "USD", "product": "router", "placed": "March 5, 2026"}
---
{"order":"ORD-48213","customer":"Dana Whitfield","total":150.0}
```

</details>

### `classify_priority_support_ticket` (cs3)

- **Template:** `Classify the priority of this support ticket as low, medium or high.\nTicket: {ticket}order ORD-{ord}\nPriority:`
- **Slots:** `ticket`, `ord`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — classify: keyword rules on all slots: question->low; refund->medium; else high
- **Cost:** $0.0003 → $0.0000; tokens 386 → 0

| Candidate | Accuracy | Confidence |
|---|---:|---:|
| classify: keyword rules on all slots: question->low; refund->medium; else high | 100% | 0.90 |
| classify: keyword rules on {ticket}: question->low; down->high; else medium | 100% | 0.80 |

<details><summary>Sample</summary>

```text
Classify the priority of this support ticket as low, medium or high.
Ticket: Hi, I was charged twice for order ORD-48213 and would like a refund for the duplicate payment.
Priority:
---
medium
```

</details>

### `which_team_owns_product` (cs4)

- **Template:** `Which team owns the product line '{line}'? Answer with the team name only.`
- **Slots:** `line`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — lookup: lookup table on {line} (3 keys)
- **Cost:** $0.0002 → $0.0000; tokens 174 → 0

| Candidate | Accuracy | Confidence |
|---|---:|---:|
| lookup: lookup table on {line} (3 keys) | 100% | 0.90 |
| lookup: lookup table on prompt (3 keys) | 100% | 0.90 |
| classify: keyword rules on {line}: speaker->Audio; camera->Imaging; else Networking | 100% | 0.90 |

<details><summary>Sample</summary>

```text
Which team owns the product line 'router'? Answer with the team name only.
---
Networking
```

</details>

### `select_language_ticket_all` (cs5)

- **Template:** `Select the reply language for this ticket. All customers in this workspace are served in English. Reply with the ISO 639-1 code.`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — constant: always returns 'en'
- **Cost:** $0.0003 → $0.0000; tokens 297 → 0

<details><summary>Sample</summary>

```text
Select the reply language for this ticket. All customers in this workspace are served in English. Reply with the ISO 639-1 code.
---
en
```

</details>

### `normalise_sku_upper_case` (cs6)

- **Template:** `Normalise this SKU to upper case: {case}`
- **Slots:** `case`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — transform: upper of {case}
- **Cost:** $0.0001 → $0.0000; tokens 114 → 0

<details><summary>Sample</summary>

```text
Normalise this SKU to upper case: rt-200-blk
---
RT-200-BLK
```

</details>

### `convert_date_iso_format` (cs7)

- **Template:** `Convert the date {date} to ISO format (YYYY-MM-DD). Reply with the date only.`
- **Slots:** `date`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — date: date '%B %d, %Y' -> '%Y-%m-%d' from {date}
- **Cost:** $0.0002 → $0.0000; tokens 204 → 0

<details><summary>Sample</summary>

```text
Convert the date March 5, 2026 to ISO format (YYYY-MM-DD). Reply with the date only.
---
2026-03-05
```

</details>

### `order_total_usd_refund` (cs8)

- **Template:** `Order total: {total} USD. Refund policy for this case: {case}% of the order total. How much should be refunded? Answer with the amount only, two decimals.`
- **Slots:** `total`, `case`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — arithmetic: percent_of of numbers in all slots
- **Cost:** $0.0003 → $0.0000; tokens 342 → 0

<details><summary>Sample</summary>

```text
Order total: 150.00 USD. Refund policy for this case: 25% of the order total. How much should be refunded? Answer with the amount only, two decimals.
---
37.50
```

</details>

### `clean_up_ticket_tags` (cs9)

- **Template:** `Clean up these ticket tags: remove duplicates (case-insensitive) and sort alphabetically. Return them comma-separated.\nTags: {tags}`
- **Slots:** `tags`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — sort: dedupe + sort asc + by casefold of list in {tags}
- **Cost:** $0.0004 → $0.0000; tokens 382 → 0

<details><summary>Sample</summary>

```text
Clean up these ticket tags: remove duplicates (case-insensitive) and sort alphabetically. Return them comma-separated.
Tags: billing, refund, Billing, router
---
billing, refund, router
```

</details>

### `write_email_subject_line` (cs10)

- **Template:** `Write the email subject line for ticket T-{ticket} from {slot2}.`
- **Slots:** `ticket`, `slot2`
- **Examples:** 9 from 9 run(s), model `acme-small`
- **Decision:** replace — fill: template 'Re: [T-{ticket}] Support request from {slot2}'
- **Cost:** $0.0005 → $0.0000; tokens 241 → 0

<details><summary>Sample</summary>

```text
Write the email subject line for ticket T-1001 from Dana Whitfield.
---
Re: [T-1001] Support request from Dana Whitfield
```

</details>

## Call-sites kept as LLM calls

### `summarise_customer_s_issue` (cs11)

- **Template:** `Summarise the customer's issue in one sentence.\n\n{sentence}order ORD-{ord}`
- **Slots:** `sentence`, `ord`
- **Examples:** 9 from 9 run(s), model `acme-large`
- **Decision:** keep LLM — free-form generation: every response is unique prose and no rule reproduces it
- **Cost:** $0.0155 → $0.0155; tokens 439 → 439

<details><summary>Sample</summary>

```text
Summarise the customer's issue in one sentence.

Hi, I was charged twice for order ORD-48213 and would like a refund for the duplicate payment.
---
Customer was double-charged for one order and wants the duplicate payment refunded.
```

</details>

### `write_short_empathetic_about` (cs12)

- **Template:** `Write a short, empathetic reply to {empathetic} about this message. Mention any concrete next step.\n\nMessage: {message}order ORD-{ord}`
- **Slots:** `empathetic`, `message`, `ord`
- **Examples:** 9 from 9 run(s), model `acme-large`
- **Decision:** keep LLM — free-form generation: every response is unique prose and no rule reproduces it
- **Cost:** $0.0282 → $0.0282; tokens 717 → 717

<details><summary>Sample</summary>

```text
Write a short, empathetic reply to Dana Whitfield about this message. Mention any concrete next step.

Message: Hi, I was charged twice for order ORD-48213 and would like a refund for the duplicate payment.
---
Hi Dana, thanks for flagging the duplicate charge - that is frustrating. I've started the refund for the extra payment and you'll see it within 3-5 business days.
```

</details>

## Before / after

```text
before: prompt ──▶ LLM ──▶ response   (every call)
after:  prompt ──▶ route() ──▶ distilled function ──▶ response
                       └─ no match / abstain ──▶ LLM ──▶ response
```

Generated by `workflow-distiller`. Re-run `verify` on held-out traces before shipping.
