# Regional rules used by the business-engine domain modules

Checked 2026-12-10 for `apps/api/src/gluons/skills/domain/compliance_regions.py` and
`apparel.py`. These are general references for drafts that an owner and a qualified adviser review.
Gluons never calls a policy or a registration compliant.

## Returns of personalised and standard goods

| Rule | Where used | Source and evidence |
|---|---|---|
| EU: no right of withdrawal for goods made to the consumer's specifications or clearly personalised | `personalised_eu` clause; apparel returns | Consumer Rights Directive 2011/83/EU, Art. 16(c), defined in Art. 2(4) ([text](https://eur-lex.europa.eu/eli/dir/2011/83/eng)). The CJEU held in *Möbel Kraft* (C-529/19, 21 October 2020) that the exception applies even before production starts. Checked through the directive text and case commentary; read the judgment before relying on edge cases |
| EU and UK: 14 days to withdraw from other distance sales | `withdrawal_eu_uk` clause; apparel returns treat a change of mind within 14 days of delivery as refundable | Directive 2011/83/EU Art. 9; UK Consumer Contracts Regulations 2013. The rule counts calendar days from delivery as an approximation |
| UK: no cancellation right for personalised goods | `personalised_uk` clause | Consumer Contracts (Information, Cancellation and Additional Charges) Regulations 2013, reg. 28(1)(b) ([text](https://www.legislation.gov.uk/uksi/2013/3134/regulation/28)) |
| UK: 30-day short-term right to reject faulty goods | `faulty_uk` clause; faulty returns always keep a refund | Consumer Rights Act 2015, s. 22 ([text](https://www.legislation.gov.uk/ukpga/2015/15/section/22)). Shorter for perishable goods; paused during a requested repair or replacement |
| EU: legal guarantee for goods that are faulty or not as described | `faulty_eu` clause | Sale of Goods Directive (EU) 2019/771 (repair, replacement, price reduction or termination). Recorded from the directive's scope, not re-read this round |

US state rules and Indian consumer rules are not drafted; the rule flags them for the owner's adviser.

## Stripe statement descriptors and card authentication

| Rule | Source and evidence |
|---|---|
| Full descriptor 5–22 characters, at least one letter, Latin characters only | [Statement descriptors](https://docs.stripe.com/get-started/account/statement-descriptors) |
| No `<` `>` `\` `'` `"` `*` | Stripe support article on descriptors; the retrieved excerpt was partly garbled, so recheck the list before relying on it |
| Prefix (shortened descriptor) 2–10 characters; at least 10 characters stay reserved for the dynamic suffix | Stripe docs above. A Connect page says at least 5 characters, which conflicts; recheck in the API reference |
| Card authentication (3DS) where strong customer authentication (EEA, UK) or an additional factor (India, domestic cards) applies | General regulatory position. The rule requires a 3DS-capable integration (Checkout or Payment Intents) and refuses the legacy Charges API or disabled 3DS for those regions; it does not decide exemptions |

## India payment rails and export paperwork

The rail comes from `archetypes.recommender.payment_rail`, so discovery and the compliance rule agree.
Export paperwork flags (GST registration, LUT for the financial year, IEC for physical exports, e-FIRA
per foreign remittance) repeat the recommender's India advisory. They are general guidance, not tax
advice; a chartered accountant confirms them before trading.
