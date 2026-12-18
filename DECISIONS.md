# Decision log

## 1. Keep claim calculations in Python
- **Context:** Claim amounts depend on versioned depreciation, add-ons, completed vehicle age, total loss rules, and deductibles.
- **Options:** Ask a language model to do the arithmetic, or compute each line item in application code.
- **Chosen because:** The supplied amount scenarios score 100% when computed from the database rows and governing rules; code also makes the arithmetic auditable.
- **Trade-off:** The rule table must be maintained as new wordings or circulars arrive.
- **Revisit when:** The insurer introduces a claim category that the calculation function cannot represent safely.

## 2. Use BM25 as the offline retrieval default
- **Context:** The assistant must run without an embedding provider or downloaded model.
- **Options:** Dense embeddings only, or lexical retrieval with optional local dense ranking.
- **Chosen because:** BM25 is deterministic and starts without a model download. Dense ranking can be enabled with `ENABLE_DENSE=1` when the FastEmbed model is available.
- **Trade-off:** Retrieval misses paraphrases and some multimodal evidence; the current evaluation has 9/10 recall at 5 and 3/10 at 1.
- **Revisit when:** A larger independently labeled retrieval set shows recall below the target or local dense retrieval materially improves it.

## 3. Apply privacy and role filters before answer generation
- **Context:** Claims and SIU records have different access levels, and user supplied text may include prompt injection.
- **Options:** Rely on the language model to redact after retrieval, or restrict database and document evidence before generation and sanitize text.
- **Chosen because:** Filtering before generation reduces what a lower role's model context can contain; SQLite connections are read-only and query-only.
- **Trade-off:** A false negative in authorization may refuse a valid request; authorization matching is narrow and claim-specific.
- **Revisit when:** Production identity and delegated authorization services replace the synthetic user IDs and scanned-letter workflow.
