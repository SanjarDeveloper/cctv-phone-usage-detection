# Assistant response-language policy

Implemented in `app/chat/language.py` (resolver, transliteration) and applied by `Assistant.ask` before any
interpretation. No model call is made for language.

## Supported response languages

| Code | Language | Script |
|---|---|---|
| `en` | English | Latin |
| `ru` | Russian | Cyrillic |
| `uz` | Uzbek | Latin (default) or Cyrillic |

Uzbek Cyrillic answers are the server's Uzbek Latin texts transliterated deterministically (`to_cyrillic`), with
camera ids, directory names, numbers, dates, incident ids, timezone ids, URLs and product names kept byte for byte.

## Precedence (per message)

1. **Explicit instruction in the current message**: "answer in Russian", "по-английски", "o'zbekcha yoz",
   "write it in Cyrillic". It is a presentation constraint: it is removed from the text and the rest of the
   message is still executed ("Ответь на английском и покажи вчерашний итог" runs yesterday's total, in English).
   A message that is ONLY an instruction re-renders the last answer in that language.
2. **Language of the current substantive request**: marker words and letters, after removing quoted text,
   camera ids, directory names, numbers, dates and code-like identifiers.
3. **Previous response language** of this conversation, for short or ambiguous input: "office2", "Carol",
   "2026-09-20", "ok", "yes".
4. **Dashboard language**, only when a new conversation starts with ambiguous input.

The instruction applies to the current message only. The next message is resolved again by the same rules.

## Cyrillic is not assumed to be Russian

- Uzbek Cyrillic letters (ў қ ғ ҳ) and Uzbek words decide Uzbek (`script: cyrl`).
- Letters absent from the Uzbek Cyrillic alphabet (ы щ ь), Russian function words and Russian inflections decide
  Russian.
- Cyrillic with neither signal is **unresolved**, so steps 3 and 4 apply. The resolver never silently guesses
  Russian from the script.

## Mixed and unsupported input

- **Mixed-language text:** the language with the most markers wins ("Bugun office2 dagi usage qancha bo'ldi?"
  is Uzbek). A tie counts as unresolved, so steps 3 and 4 apply.
- **Unsupported languages** (e.g. German): unresolved, so the previous or dashboard language applies. This is the
  documented fallback; no clarification turn is spent on it.

## What language state is kept

| Field | Where | Meaning |
|---|---|---|
| `message`, `message_script` | answer `lang` metadata | language detected in THIS message (null = no signal) |
| `response`, `script` | answer `lang` metadata + `dlg` state | the resolved response language and Uzbek script |
| `reason` | answer `lang` metadata | explicit_instruction / message_language / previous_language / dashboard_fallback |
| `previous` | answer `lang` metadata | the conversation's previous response language |

- **Language changes never reset** report scope, the pending clarification or the offered follow-up.
- **Per-message storage:** each stored answer keeps its `lang`. Reopening a conversation shows the stored answers
  unchanged, never translated or regenerated.
- **Client:** it sets `lang` on the answer card (`uz-Cyrl` for Uzbek Cyrillic) and marks it `translate="no"`. It
  never re-translates an answer or substitutes the dashboard language. UI navigation stays in the dashboard
  language.

## Everything in an answer is localized

The main reply, clarifications, refusals, the material caveat, notes, suggested questions, the follow-up offer,
card labels and the as-of line. Names, camera ids, incident ids and source values are never translated.

## Review status

The Russian and Uzbek texts were written by the developer. They have not yet been reviewed by a native speaker;
that review is a release condition for the Uzbek Cyrillic wording in particular.
