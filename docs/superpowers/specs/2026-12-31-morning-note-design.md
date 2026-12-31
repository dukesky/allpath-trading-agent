# Morning note: one message, asked once, answered with a tap

Flag: `MORNING_NOTE` / `SHADOW_MORNING_NOTE`, off by default. With it off nothing changes.

## Problem

An owner of a self-running agent gets a brief, up to three long questions and cards, in separate
messages, after the close. The same matter is asked again the next evening in other words, even
when it was answered. A rule the owner keeps rejecting keeps asking. Answering means typing.

## Principles

1. One scheduled message a day, before the open. Order cards still come when a rule fires.
2. The one thing worth knowing comes first. A quiet day says so and asks nothing.
3. A matter is one record, asked once. It comes back only on a snooze date, a near deadline,
   or a material change, and then says what changed.
4. Every question has two or three concrete answers as buttons, plus "ask next week" and "talk".
5. An answer has a visible result: at once on the message, and in the next note.
6. Facts and numbers come from code. The model picks matters and words the choices; a text with a
   number that is not in the facts is dropped.
7. A tap records a view, or runs an existing owner control. It never places an order.

## Parts

**Asks (`asks` table).** account, topic (closed list), subject, title, why, said, options, facts,
due, status (open / answered / snoozed / expired), answer, view id, timestamps. Key: account + topic +
subject. Topics: `option_expiry`, `breaker`, `target_near`, `overweight`, `view_conflict`,
`view_expiring`, `rule_repeats`, `big_move`, `other`.

**Note.** At 09:00 ET on trading days, replaces the evening brief and check-in on Telegram for that account.
Lines: yesterday; the one thing to look at; what came of your answers; then the first ask. The message
is edited in place through the deck, and ends with what the agent is watching. The nightly chain still
writes the reflection; the note is prepared from it.

**Order card.** Question first, price against the rule, the agent's advice with the reason, what
doing nothing means. After the third rejection in a row of the same rule: "don't ask for 30 days",
with undo. The rule file is untouched; a quieted rule is logged and listed on the Desk.

**Desk.** The same deck at the top of the portfolio, from `/api/v1/today`, with the watching list
and the quiet rules. An answer in one place closes it in the other.

## Decisions after the blind comparison

Two independent reviewers preferred this design over the current messages; these are their corrections.

1. **Which matters, decided in code.** Detectors find `option_expiry` (21 days or less), `breaker` (tripped),
   `target_near` (within 5% of an armed rule), `overweight` (above the strategy's own maximum), `view_expiring`
   (3 days or less), `rule_repeats` (3 rejections in a row), `big_move` (8% in a day), and `pending_revision`. The
   model may add at most one `view_conflict` / `other` ask a night and may word the headline, both number-checked;
   without a model the note still goes out. At most three asks a day, by deadline, then money at stake;
   the rest are counted in one line.
2. **Each ask carries what the decision needs**, computed in code; a fact that is missing is left out, never guessed:
   - option: contracts, cost, last mark with its date ("old quote" when over a day old), what is left of the cost,
     how far the stock is from the strike, how many contracts each choice means, what letting it expire means;
   - breaker: peak and now in dollars, since when, the trip level, how many strategies are auto and what a reset
     changes (nothing goes back to auto by itself; the peak restarts from today, so the next trip level is lower);
   - target / overweight: cost, price, share of the portfolio, the exact rule and its size;
   - revision: old → new per change, one line of why, what doing nothing means.
3. **Risky taps take two.** Breaker reset asks again, saying what it changes. Every answer has Undo until the next note.
   Undoing a reset restores the saved peak and trip time.
4. **No false fills.** An answer about a holding ends with "nothing has been bought or sold" and, for a mirrored
   account, that the owner places the order. A check mark alone is never used for a trade idea.
5. **Quiet is honest.** "Nothing needs you right now; if a rule fires after the open you will get a card."
   No "nothing for you today".
6. **A repeating rule is a rule problem.** From the third rejection in a row the card offers "Change the rule" (a
   framed chat turn: the agent drafts a revision) as well as "Quiet for 30 days". Quiet never applies to a sell
   rule that acts as a stop, and ends early if price moves 10% from where it was quieted.
7. **Away and back.** Unanswered asks stay one row each; facts are recomputed when shown or tapped. A new note
   takes the buttons off the previous one. An ask past its due date closes itself and says so. After an absence the first line
   is the existing catch-up sentence. A tap on an ask whose facts moved shows the new facts first.
8. **Revisions proposed overnight wait for the note** on this account instead of being pushed in the evening. They
   resolve through the existing approval path, nonce and audit included.
9. **Plain words.** No "covered call", "mark", "breaker tripped" without a plain equivalent beside it.
10. Never lost: if the note cannot be sent by 12:00 ET, the reason is logged and the asks stay for the Desk.

Out of scope: the paper account, order routing, the risk gate, email digest, changes to reflection's reasoning.
