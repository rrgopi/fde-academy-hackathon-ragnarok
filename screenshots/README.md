# Screenshots

## The working product

![The assistant answering who may approve the payable amount on claim CL-26-0003895, with its sources](01_product_answer.png)

The `/voice` page answering "Who has the authority to approve the payable amount on claim CL-26-0003895?" The answer is Claims Manager. The payable amount is ₹1,09,200, and scanned circular 44 lowered the executive's limit to ₹1,00,000 for Region West-3 flood claims. The sources name the circular, the wording clauses and the database tables.

## Key moments from the build

### 1. First good answers: every golden amount right to the rupee

![Calculator output matching all seven golden payable amounts](02_golden_amounts.png)

The payable calculator, in Python with rates read from the wordings at start-up, matches all seven golden amounts in the kit: B4, B5, B6, B7, D5, D6 and E1.

### 2. A failure found and fixed: the scanned circular's hidden text layer

![Circular 44 hidden text layer versus OCR of the image](03_scan_trap_fixed.png)

Circular LS/CL/2026/44 is a scan with a hidden text layer. The layer says a Claims Executive approves up to ₹1,60,000; the image itself says ₹1,00,000. Reading scans from the image, never the layer, turns the approver for claim CL-26-0003895 from Claims Executive into the correct Claims Manager.

### 3. Retrieval measured: recall@5 from 0.79 to 0.97

![recall@5 for page chunks, clause chunks and the shipped design](04_recall_at_5.png)

On 39 labelled questions of our own: page chunks with plain BM25 reach 0.79; clause chunks reach 0.95; adding status and access filters, authority ranking, stemming and synonyms reaches 0.97.

### 4. Points: 96 of 110 with no model key

![Scorer, own tests and contract tests](05_scores_and_tests.png)

The first full scorer run gave 91 of 110. After fixing whole-word matching (so "electric" no longer matched "electrical") and keeping file names out of the masker, it reached 96 of 110, with no model key configured. Our own 24 questions on other claims pass 24 of 24, and the 7 contract tests pass.
