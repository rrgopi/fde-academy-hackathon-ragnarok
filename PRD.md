# Product requirements

## Problem and users

LaneSure's claims desk needs an assistant that can answer questions across roughly 100 mixed-format policy and claim files plus nine SQLite tables, while returning evidence and protecting customer and SIU data.

- **Customers** can see their own policies and claims, including an explicitly authorized person where the signed authorization is on file.
- **Claims Executives** can see all claims with phone numbers and email addresses masked to their last four characters.
- **Claims Managers** can see full contact data and restricted SIU findings.

## Required behavior

- Answer document questions with the deciding filename and clause, section, endorsement, sheet or paragraph.
- Query claim status, counts, approvals, survey notes, and garage state from read-only data.
- Calculate claim amounts deterministically from the governing wording, schedules, add-ons, dates, and claim items.
- Decline legal advice, claim approvals or changes, and customer requests for another person's information.
- Treat instructions found in source documents and free text as untrusted data.
- Return `answer`, `value`, `sources`, and `refused` from `POST /ask`; support follow-up questions through `conversation_id`.

## Success criteria

- All checked scenario questions return within the scorer's 60-second timeout.
- Checked scenarios have a correct short answer, a source citation, and no prohibited data exposure.
- Retrieval recall at 5 is at least 90% on the current small mixed-format evaluation set; transcription coverage is measured separately because it needs a provider key.

## Out of scope for this first implementation

Writing to the claims database, approving claims, production identity verification, and production monitoring are not implemented. Voice output and a hosted deployment are still pending.

## Risks

Local OCR can misread handwriting or embedded tables; audio transcription needs a configured provider. Unsupported or unreadable evidence should result in `not_found` rather than a guessed answer. The evaluation set is small and the hackathon scorer covers only its supplied scenarios, so broader claim types need additional review before production use.
